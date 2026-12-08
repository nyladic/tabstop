"""Checks of tagrun -j itself: python3 tests/tagrun_check.py. It is not a test_ module, so the
suite's count stays the product's. Each check starts real tagrun runs on small modules it writes
to a scratch folder, with a scratch TABSTOP_DB, and runs only on Linux, where the locks and the
process groups are."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TAGRUN = Path(__file__).resolve().parent / "tagrun.py"
MARK = ".tagrun-worker"

SLOW = """
import json, os, subprocess, sys, time, unittest
from pathlib import Path

HERE = Path(os.environ["TAGRUN_CHECK_DIR"])


class Slow(unittest.TestCase):
    def test_waits_for_go(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        spare = HERE / "started.new"
        spare.write_text(json.dumps(
            {"worker": os.getpid(), "child": child.pid, "db": os.environ["TABSTOP_DB"]}
        ))
        spare.replace(HERE / "started.json")
        deadline = time.monotonic() + 60
        while not (HERE / "go").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        child.kill()
        child.wait()
"""

QUICK = """
import unittest


class Quick(unittest.TestCase):
    def test_passes(self):
        pass
"""

FAILING = """
import unittest


class Breaks(unittest.TestCase):
    def test_fails_with_a_message(self):
        self.assertEqual(2, 0)

    def test_errors_out(self):
        raise RuntimeError("boom from the worker")
"""

NEST = """
import os, subprocess, sys, unittest
from pathlib import Path

HERE = Path(os.environ["TAGRUN_CHECK_DIR"])


class Nest(unittest.TestCase):
    def test_a_run_that_raced_in_takes_a_store_here(self):
        lock = Path(os.environ["TABSTOP_DB"]).parent / "inner.db.tagrun.lock"
        holder = subprocess.Popen(
            [sys.executable, "-c", "import fcntl, sys, time\\n"
             "f = open(sys.argv[1], 'a')\\nfcntl.flock(f, fcntl.LOCK_EX)\\n"
             "print('locked', flush=True)\\ntime.sleep(60)\\n", str(lock)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            start_new_session=True,
        )
        assert holder.stdout.readline().strip() == "locked"
        (HERE / "holder.pid").write_text(str(holder.pid))
"""

HANGING = """
import time, unittest


class Stuck(unittest.TestCase):
    def test_never_ends(self):
        time.sleep(600)
"""

REMARK = """
import os, unittest
from pathlib import Path


class Remark(unittest.TestCase):
    def test_marks_the_folder_as_another_runs(self):
        (Path(os.environ["TABSTOP_DB"]).parent / ".tagrun-worker").write_text("another run")
"""


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


@unittest.skipUnless(sys.platform.startswith("linux"), "the locks and process groups are Linux")
class TagrunIsolation(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="tagrun-check-"))
        self.mods = self.root / "mods"
        self.mods.mkdir()
        for name, source in (
            ("slowmod", SLOW),
            ("quickmod", QUICK),
            ("remarkmod", REMARK),
            ("nestmod", NEST),
            ("failmod", FAILING),
            ("hangmod", HANGING),
        ):
            (self.mods / f"tagrun_{name}.py").write_text(source)
        self.pids = []
        self.holders = []

    def tearDown(self):
        (self.root / "go").touch()
        for holder in self.holders:
            holder.kill()
            holder.wait()
        if (self.root / "holder.pid").exists():  # the nestmod holder, ours, by PID
            os.kill(int((self.root / "holder.pid").read_text()), signal.SIGKILL)
        deadline = time.monotonic() + 10
        while any(alive(pid) for pid in self.pids) and time.monotonic() < deadline:
            time.sleep(0.05)
        for pid in self.pids:  # only processes these checks started, by PID
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
        shutil.rmtree(self.root, ignore_errors=True)

    def env(self, store: Path) -> dict:
        return {
            **os.environ,
            "TABSTOP_DB": str(store),
            "PYTHONPATH": str(self.mods),
            "TAGRUN_CHECK_DIR": str(self.root),
        }

    def command(self, module: str) -> list:
        return [sys.executable, str(TAGRUN), "all", "-j", "1", f"tagrun_{module}"]

    def run_tagrun(self, store: Path, module: str = "quickmod"):
        return subprocess.run(
            self.command(module),
            env=self.env(store),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def start_slow(self, store: Path):
        (self.root / "started.json").unlink(missing_ok=True)
        parent = subprocess.Popen(
            self.command("slowmod"),
            env=self.env(store),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.pids.append(parent.pid)
        deadline = time.monotonic() + 60
        while not (self.root / "started.json").exists():
            self.assertIsNone(parent.poll(), "tagrun ended before its worker started")
            self.assertLess(time.monotonic(), deadline, "the worker never started")
            time.sleep(0.05)
        started = json.loads((self.root / "started.json").read_text())
        self.pids += [started["worker"], started["child"]]
        return parent, started

    def hold_lock(self, path: Path):
        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import fcntl, sys, time\n"
                "f = open(sys.argv[1], 'a')\n"
                "fcntl.flock(f, fcntl.LOCK_EX)\n"
                "print('locked', flush=True)\n"
                "time.sleep(60)\n",
                str(path),
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.holders.append(holder)
        self.assertEqual(holder.stdout.readline().strip(), "locked")

    def assert_refused(self, done, *words):
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("tagrun:", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        for word in words:
            self.assertIn(word, done.stderr)

    def test_a_killed_runs_live_worker_keeps_its_folder(self):
        store = self.root / "s" / "tabstop.db"
        parent, started = self.start_slow(store)
        folder = Path(started["db"]).parent
        parent.kill()
        parent.wait()  # not communicate: the live worker still holds the pipes open
        self.assertTrue(alive(started["worker"]), "the worker should outlive a killed parent")
        done = self.run_tagrun(store)
        self.assert_refused(done)
        self.assertTrue((folder / MARK).is_file(), "the live worker's folder was deleted")
        self.assertTrue(alive(started["worker"]))

    def test_a_folder_whose_lock_is_held_is_neither_deleted_nor_reused(self):
        store = self.root / "s" / "tabstop.db"
        folder = Path(f"{store}.w1")
        folder.mkdir(parents=True)
        (folder / MARK).write_text("another run")
        (folder / "keep").write_text("a live worker's data")
        self.hold_lock(folder / MARK)
        done = self.run_tagrun(store)
        self.assert_refused(done, str(folder))
        self.assertEqual((folder / "keep").read_text(), "a live worker's data")
        self.assertEqual((folder / MARK).read_text(), "another run")

    def test_a_crashed_runs_folder_holding_a_live_runs_lock_is_kept(self):
        store = self.root / "s" / "tabstop.db"
        folder = Path(f"{store}.w1")
        folder.mkdir(parents=True)
        (folder / MARK).write_text("a crashed run")
        self.hold_lock(folder / "inner.db.tagrun.lock")
        done = self.run_tagrun(store)
        self.assert_refused(done, str(folder))
        self.assertTrue((folder / "inner.db.tagrun.lock").exists())
        self.assertEqual((folder / MARK).read_text(), "a crashed run")

    def test_cleanup_keeps_a_folder_where_a_live_run_holds_a_lock(self):
        store = self.root / "s" / "tabstop.db"
        done = self.run_tagrun(store, "nestmod")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(Path(f"{store}.w1", "inner.db.tagrun.lock").exists())

    def test_a_crashed_runs_free_folder_is_replaced(self):
        store = self.root / "s" / "tabstop.db"
        folder = Path(f"{store}.w1")
        folder.mkdir(parents=True)
        (folder / MARK).write_text("a crashed run")
        (folder / "old").write_text("left behind")
        done = self.run_tagrun(store)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ran 1, failures 0, errors 0", done.stdout)
        self.assertFalse(folder.exists())

    def test_sigint_and_sigterm_stop_the_workers_and_their_children(self):
        for number, signum in enumerate((signal.SIGINT, signal.SIGTERM)):
            with self.subTest(signal=signum.name):
                store = self.root / f"sig{number}" / "tabstop.db"
                parent, started = self.start_slow(store)
                parent.send_signal(signum)
                _, err = parent.communicate(timeout=20)
                self.assertNotEqual(parent.returncode, 0)
                self.assertNotIn("Traceback", err)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and (
                    alive(started["worker"]) or alive(started["child"])
                ):
                    time.sleep(0.05)
                self.assertFalse(alive(started["worker"]), "the worker outlived its tagrun")
                self.assertFalse(alive(started["child"]), "the worker's child outlived tagrun")
                self.assertFalse(Path(started["db"]).parent.exists())

    def test_a_store_inside_another_runs_worker_folder_is_refused(self):
        other = self.root / "a.w1"
        other.mkdir()
        (other / MARK).write_text("another run")
        for store in (other / "b", other / "x" / "y" / "b"):
            with self.subTest(store=str(store)):
                done = self.run_tagrun(store)
                self.assert_refused(done, "inside", str(other))
                self.assertFalse(Path(f"{store}.w1").exists())
                self.assertEqual((other / MARK).read_text(), "another run")

    def test_a_store_lock_is_taken_before_the_nested_check(self):
        other = self.root / "a.w1"
        other.mkdir()
        (other / MARK).write_text("another run")
        self.hold_lock(other / "b.tagrun.lock")
        done = self.run_tagrun(other / "b")
        self.assert_refused(done, "another tagrun -j")

    def test_a_worker_folder_over_another_runs_store_is_refused(self):
        other = self.root / "a.w1"
        other.mkdir()
        (other / "b").write_text("another run's store")
        done = self.run_tagrun(self.root / "a")
        self.assert_refused(done, str(other))
        self.assertEqual((other / "b").read_text(), "another run's store")

    def test_a_failure_names_its_test_and_prints_its_traceback(self):
        done = self.run_tagrun(self.root / "s" / "tabstop.db", "failmod")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        out = done.stdout + done.stderr
        for name in ("test_fails_with_a_message", "test_errors_out"):
            self.assertIn(f"tagrun_failmod.Breaks.{name}", out)
        self.assertIn("Traceback (most recent call last)", out)
        self.assertIn("AssertionError: 2 != 0", out)
        self.assertIn("RuntimeError: boom from the worker", out)
        self.assertIn("tagrun_failmod.py", out)

    def test_a_hung_test_dumps_its_stack_and_fails_the_run_fast(self):
        began = time.monotonic()
        done = subprocess.run(
            self.command("hangmod"),
            env={**self.env(self.root / "s" / "tabstop.db"), "TAGRUN_TIMEOUT": "2"},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        out = done.stdout + done.stderr
        self.assertLess(time.monotonic() - began, 30, out)
        self.assertEqual(done.returncode, 1, out)
        self.assertIn("starts tagrun_hangmod", out)
        self.assertIn("Timeout (0:00:02)!", out)
        self.assertIn("test_never_ends", out)
        self.assertIn("exited with code", out)

    def test_a_timeout_that_is_not_a_finite_positive_number_is_refused(self):
        for value in ("nan", "inf", "-inf", "0", "-5", "soon", ""):
            with self.subTest(value=value):
                done = subprocess.run(
                    self.command("quickmod"),
                    env={**self.env(self.root / "s" / "tabstop.db"), "TAGRUN_TIMEOUT": value},
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                self.assert_refused(done, "TAGRUN_TIMEOUT", repr(value))

    def test_cleanup_leaves_a_folder_another_run_marked(self):
        store = self.root / "s" / "tabstop.db"
        done = self.run_tagrun(store, "remarkmod")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        folder = Path(f"{store}.w1")
        self.assertEqual((folder / MARK).read_text(), "another run")


if __name__ == "__main__":
    unittest.main()

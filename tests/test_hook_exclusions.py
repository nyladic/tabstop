"""Watchdog coverage through the hook, persisted legacy timestamp, batch-scoped erase parents."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import os
import sys
import time
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

import readlib
from readlib import Case, hook_home, new


class Review(Case):
    def setUp(self):
        super().setUp()
        self.repo = self.dir / "shop"
        (self.repo / ".git").mkdir(parents=True)
        self.cwd = str(self.repo.resolve())
        self.scope_only(self.cwd)
        self.fake = self.session("h1", self.cwd, at=readlib.START)
        env = mock.patch.dict(
            os.environ,
            {
                "TABSTOP_DB": str(self.db_path),
                "TABSTOP_TRANSCRIPTS": str(self.root),
                "TABSTOP_READER": "off",
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def line(self, at=None):
        entry = {
            "type": "user",
            "uuid": f"u{time.monotonic_ns()}",
            "cwd": self.cwd,
            "message": {"role": "user", "content": "x"},
            "turnOrigin": "human",
        }
        if at:
            entry["timestamp"] = at
        return (json.dumps(entry) + "\n").encode()

    @new
    def test_dispatcher_watchdog_stays_armed_through_the_hook(self):
        from tabstop.hooks import entry

        slow = types.ModuleType("tabstop.hooks.prompt")
        slow.prompt = lambda _stdin: time.sleep(1.5)
        left, out = [], io.StringIO()
        patched = dict(entry.HOOKS, prompt=("UserPromptSubmit", 0.2, "failed", "too slow"))
        with (
            mock.patch.dict(sys.modules, {"tabstop.hooks.prompt": slow}),
            mock.patch.object(entry, "HOOKS", patched),
            mock.patch.object(entry, "leave", left.append),
            mock.patch("sys.stdin", io.StringIO("{}")),
            redirect_stdout(out),
        ):
            entry.run_hook("prompt")
        self.assertEqual(
            left, [0], "the dispatcher's watchdog fired while the hook was still running"
        )
        self.assertIn("too slow", out.getvalue())

    @new
    def test_state_zero_resolution_is_persisted(self):
        self.fake.raw(self.line("2026-11-01T10:00:00Z"))
        self.E.hooks_catchup.read_own(
            self.db,
            {"cwd": self.cwd, "session_id": "h1", "transcript_path": str(self.fake.path)},
            time.monotonic() + 5,
        )
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")
        self.assertEqual(
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path)),
            "2026-11-01T10:00:00Z",
        )
        row = self.sql("SELECT first_state, first_at FROM sources")[0]
        self.assertEqual((row[0], row[1]), (1, "2026-11-01T10:00:00Z"))
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")
        self.fake.path.write_bytes(self.line())
        info = self.fake.path.stat()
        self.sql(
            "UPDATE sources SET seen_size = ?, seen_mtime = ?, inode = ?",
            info.st_size,
            info.st_mtime_ns,
            info.st_ino,
        )  # the reader has seen this file
        self.assertEqual(self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path)), "")
        self.assertEqual(
            self.sql("SELECT first_state FROM sources")[0][0],
            2,
            "a whole small file with none resolves to 2",
        )

    @new
    def test_ingest_does_not_scan_global_erase_history(self):
        self.fake.typed("one")
        call = {
            "type": "assistant",
            "uuid": "a-call",
            "cwd": self.cwd,
            "timestamp": "2026-11-01T10:00:01Z",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Bash",
                        "input": {"command": "pytest -q"},
                    }
                ],
            },
        }
        self.fake.raw((json.dumps(call) + "\n").encode())
        seen = []
        self.db.set_trace_callback(seen.append)
        try:
            self.E.store_reader.read_batch(self.db, self.fake.path, readlib.NOW, None)
        finally:
            self.db.set_trace_callback(None)
        self.assertTrue(any("pending_tests" in q for q in seen), "the batch parked a test call")
        self.assertEqual(
            [
                q
                for q in seen
                if "FROM note_rows" in q and "action = 'erase'" in q and "event_ref IN" not in q
            ],
            [],
        )
        self.assertEqual(
            [
                q
                for q in seen
                if "SELECT ref FROM actions WHERE action = 'erase'" in q and "IN (" not in q
            ],
            [],
        )


if __name__ == "__main__":
    unittest.main()


class Part2(Review):
    @new
    def test_blocked_stdout_does_not_defeat_the_watchdog(self):
        import subprocess

        code = r"""
import os, sys, time, types, fcntl
r, w = os.pipe()
os.set_blocking(w, False)
try:
    while True: os.write(w, b"x" * 65536)
except BlockingIOError: pass
os.set_blocking(w, True)
os.dup2(w, 1)  # stdout is a full pipe nobody reads
sys.path.insert(0, {!r})
slow = types.ModuleType("tabstop.hooks.prompt"); slow.prompt = lambda s: time.sleep(30)
sys.modules["tabstop.hooks.prompt"] = slow
from tabstop.hooks import entry
entry.HOOKS["prompt"] = ("UserPromptSubmit", 0.2, "failed", "too slow")
sys.stdin = open(os.devnull)
entry.run_hook("prompt")
""".format(str(readlib.ROOT / "src"))
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, timeout=15, cwd=str(self.dir)
        )
        self.assertEqual(done.returncode, 0)

    @new
    def test_a_broken_debug_echo_cannot_stop_the_log_line(self):
        guard = self.E.hooks_guard
        env = {"TABSTOP_DB": str(self.dir / "x.db"), "TABSTOP_DEBUG": "1"}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(guard.emit, "err", side_effect=OSError("broken stderr")),
        ):
            try:
                raise ValueError("x")
            except ValueError:
                guard.record_hook_failure("prompt")
        self.assertRegex((self.dir / "hook-errors.log").read_text(), r" prompt ValueError at ")

    @new
    def test_hold_takes_the_claim_without_printing(self):
        from tabstop.hooks import entry

        entry.reopen()
        out = io.StringIO()
        dog = self.E.hooks_guard.Watchdog(5, "Stop", "late")
        with redirect_stdout(out):
            self.assertIs(dog.hold(), True)
            self.assertIs(dog.say("x"), False, "the claim is held: the watchdog's say is silent")
            self.assertIs(dog.hold(), False)
        self.assertEqual(out.getvalue(), "")
        entry.reopen()

    @new
    def test_say_returns_whether_this_call_printed(self):
        from tabstop.hooks import entry

        entry.reopen()
        out = io.StringIO()
        dog = self.E.hooks_guard.Watchdog(5, "Stop", "late")
        with redirect_stdout(out):
            self.assertIs(dog.say("one"), True)
            self.assertIs(dog.say("two"), False, "the claim is taken: nothing printed")
        self.assertEqual(out.getvalue(), "one\n")
        entry.reopen()

    @new
    def test_two_watchdogs_print_once(self):
        from tabstop.hooks import entry

        out, left = io.StringIO(), []
        dog = self.E.hooks_guard.Watchdog(0.1, "Stop", "late")
        with (
            mock.patch.object(hook_home(self.E, "guard"), "leave", left.append),
            redirect_stdout(out),
        ):
            self.assertTrue(entry.claim())  # the dispatcher's watchdog (or the hook) already spoke
            dog.fire()
        self.assertEqual(
            (out.getvalue(), left), ("", [0]), "the second watchdog stays silent and still exits"
        )

    @new
    def test_persisted_fallback_never_overwrites_newer_reader_evidence(self):
        self.fake.raw(self.line("2026-11-01T10:00:00Z"))
        self.E.hooks_catchup.read_own(
            self.db,
            {"cwd": self.cwd, "session_id": "h1", "transcript_path": str(self.fake.path)},
            time.monotonic() + 5,
        )
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")
        real = hook_home(self.E, "prompt").head_timestamp

        def racing(path):
            self.sql(
                "UPDATE sources SET first_state = 1, first_at = '2026-11-01T09:00:00Z', read_to = "
                "read_to + 1"
            )
            return real(path)

        with mock.patch.object(hook_home(self.E, "prompt"), "head_timestamp", racing):
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path))
        row = self.sql("SELECT first_state, first_at FROM sources")[0]
        self.assertEqual((row[0], row[1]), (1, "2026-11-01T09:00:00Z"))
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")

        def moved(path):
            self.sql("UPDATE sources SET read_to = read_to + 1")
            return real(path)

        with mock.patch.object(hook_home(self.E, "prompt"), "head_timestamp", moved):
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path))
        self.assertEqual(
            self.sql("SELECT first_state FROM sources")[0][0], 0, "a moved cursor writes nothing"
        )


class Part3(Review):
    CHILD = r"""
import os, sys, time, types
r, w = os.pipe()
%(setup)s
os.dup2(w, 1)
sys.path.insert(0, %(src)r)
import tabstop.hooks
sys.modules["tabstop.hooks.prompt"] = None  # the import fails
from tabstop.hooks import entry
sys.stdin = open(os.devnull)
entry.run_hook("prompt")
"""

    def child(self, setup):
        import subprocess

        code = self.CHILD % {"setup": setup, "src": str(readlib.ROOT / "src")}
        return subprocess.run(
            [sys.executable, "-c", code], capture_output=True, timeout=15, cwd=str(self.dir)
        )

    @new
    def test_import_failure_with_a_full_pipe_still_exits_zero(self):
        full = (
            "os.set_blocking(w, False)\ntry:\n    while True: os.write(w, b'x' * "
            "65536)\nexcept BlockingIOError: pass\nos.set_blocking(w, True)"
        )
        self.assertEqual(self.child(full).returncode, 0)

    @new
    def test_import_failure_with_a_closed_reader_still_exits_zero(self):
        self.assertEqual(self.child("os.close(r)").returncode, 0)

    @new
    def test_fallback_persists_only_for_the_file_the_evidence_describes(self):
        self.fake = self.session("h2", self.cwd, at=readlib.START)
        self.fake.raw(self.line("2026-11-01T10:00:00Z"))
        self.E.hooks_catchup.read_own(
            self.db,
            {"cwd": self.cwd, "session_id": "h2", "transcript_path": str(self.fake.path)},
            time.monotonic() + 5,
        )
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")
        real = self.E.hooks_prompt.head_timestamp

        def replaced(path):
            os.unlink(path)
            path.write_bytes(
                self.line("2026-11-09T10:00:00Z")
            )  # a different file now sits at the path
            return real(path)

        with mock.patch.object(hook_home(self.E, "prompt"), "head_timestamp", replaced):
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path))
        self.assertEqual(
            self.sql("SELECT first_state FROM sources")[0][0],
            0,
            "nothing is written for a replaced file",
        )


class Part4(Review):
    @new
    def test_fallback_persists_nothing_when_the_file_changes_during_the_scan(self):
        self.fake = self.session("h3", self.cwd, at=readlib.START)
        self.fake.raw(self.line("2026-11-01T10:00:00Z"))
        self.E.hooks_catchup.read_own(
            self.db,
            {"cwd": self.cwd, "session_id": "h3", "transcript_path": str(self.fake.path)},
            time.monotonic() + 5,
        )
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")
        real, calls, path = os.fstat, [], self.fake.path

        def changing(fd):
            calls.append(fd)
            result = real(fd)
            if len(calls) == 1:  # after the first look at the descriptor, before the second
                with open(path, "ab") as grow:
                    grow.write(self.line())
            return result

        with mock.patch.object(os, "fstat", changing):
            self.E.hooks_prompt.first_timestamp(self.db, str(path))
        self.assertGreaterEqual(
            len(calls), 2, "the descriptor is looked at before and after the read"
        )
        self.assertEqual(self.sql("SELECT first_state FROM sources")[0][0], 0)

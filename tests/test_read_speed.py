"""The quick checks that let a first read skip slow work must never change what it finds."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import re
import shlex
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.core import testparse
from tabstop.ingest import runscan
from tabstop.ingest.transcript import scan_claude
from tabstop.store import connection, parallel, scope
from tabstop.store import reader as store_reader
from test_scope import ScopeTest

COMMANDS = [
    "git commit -m 'fix'",
    'git com"mit" -m x',
    "g\\it commit -m x",
    "git -C /repo commit -am 'x'",
    "git -c user.name=x commit",
    "cd /repo && git add . && git commit -m \"$(cat <<'EOF'\nfix: x\nEOF\n)\"",
    "echo git; echo commit",
    "git log --grep commit",
    "echo 'git commit'",
    "git status | grep commit",
    "pytest -q",
    '"pytest" -q',
    "py\\test -q",
    "python3 -m unittest tests.test_x",
    "PYTHONPATH=src python3 -m pytest tests",
    "env FOO=1 go test ./...",
    "timeout 60 cargo +nightly test",
    "cd web && npm run test 2>&1 | tail -5",
    "npx jest --runInBand; echo $?",
    "yarn vitest run",
    "bundle exec rspec spec/x_spec.rb",
    "make -j4 test",
    "./mvnw -q test",
    "cat <<go\nbody\ngo test",
    "cat <<EOF\ngo test\nEOF",
    "nohup pytest &",
    "grep -r test src",
    "ls tests/",
    "echo latest",
    "",
    "'unterminated",
]


def commit_by_shlex(command: str) -> bool:
    """The commit check without its quick test, as it was."""
    for segment in runscan.SEGMENTS.split(command):
        try:
            words = shlex.split(segment)
        except ValueError:
            continue
        if words[:1] == ["git"] and runscan._verb(words[1:]) == "commit":
            return True
    return False


class QuickChecks(unittest.TestCase):
    def test_the_commit_check_agrees_with_shlex_on_every_command(self):
        for command in COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(runscan.is_commit(command), commit_by_shlex(command))

    def test_the_test_check_agrees_with_the_full_parse_on_every_command(self):
        for command in COMMANDS:
            for background in (False, True):
                with self.subTest(command=command, background=background):
                    quick = testparse.recognise(command, background)
                    with mock.patch.object(testparse, "ANY_RUNNER", re.compile("")):
                        full = testparse.recognise(command, background)
                    self.assertEqual(quick, full)

    def test_every_runner_is_in_the_quick_check(self):
        for name, pattern in testparse.RUNNERS:
            with self.subTest(runner=name):
                self.assertIn(pattern.pattern, testparse.ANY_RUNNER.pattern)


class FolderMemo(unittest.TestCase):
    def test_a_batch_resolves_each_folder_once_and_follows_every_change(self):
        lines = []
        for number, cwd in enumerate(["/a", "/a", "/b", "/a", "/a"]):
            lines.append(
                {
                    "type": "user",
                    "cwd": cwd,
                    "uuid": f"u{number}",
                    "timestamp": "2026-11-21T08:00:00Z",
                    "turnOrigin": "human",
                    "message": {"role": "user", "content": f"step {number}"},
                }
            )
        calls = []

        def locate(cwd, current):
            calls.append((cwd, current))
            return cwd, cwd

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.jsonl"
            path.write_text("".join(json.dumps(line) + "\n" for line in lines))
            scan = scan_claude(path, locate=locate)
        self.assertEqual(calls, [("/a", ""), ("/a", "/a"), ("/b", "/a"), ("/a", "/b")])
        self.assertEqual([event.cwd for event in scan.events], ["/a", "/a", "/b", "/a", "/a"])


def said(number: int, at: str = "2026-11-21T08:00:00Z") -> str:
    return json.dumps(
        {
            "type": "user",
            "cwd": "/a",
            "uuid": f"u{number}",
            "timestamp": at,
            "turnOrigin": "human",
            "message": {"role": "user", "content": f"step {number}"},
        }
    )


def scanned(*lines: str):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "s.jsonl"
        path.write_text("".join(line + "\n" for line in lines))
        return scan_claude(path), path.stat().st_size


class RequestLogs(unittest.TestCase):
    LOG = '{"type":"api-request","sessionId":"s","timestamp":"2026-11-21T07:00:00Z","params":{}}'

    def test_a_request_log_line_after_the_first_timestamp_is_passed_unread(self):
        broken = '{"type":"api-request","params":{"cut off'  # never parsed, so it stops nothing
        scan, size = scanned(said(0), broken, said(1))
        self.assertEqual(scan.error, "")
        self.assertEqual(scan.settled, size)
        self.assertEqual([event.text for event in scan.events], ["step 0", "step 1"])

    def test_a_request_log_line_that_names_a_folder_is_followed(self):
        moved = '{"type":"api-request-extra","cwd":"/b","timestamp":"2026-11-21T08:00:01Z"}'
        scan, _ = scanned(said(0), moved, said(1).replace('"cwd": "/a"', '"cwd": ""'))
        self.assertEqual([event.cwd for event in scan.events], ["/a", "/b"])

    def test_a_request_log_line_that_spells_the_folder_key_with_escapes_is_followed(self):
        moved = '{"type":"api-request","\\u0063w\\u0064":"/b","timestamp":"2026-11-21T08:00:01Z"}'
        self.assertEqual(json.loads(moved)["cwd"], "/b")
        scan, _ = scanned(said(0), moved, said(1).replace('"cwd": "/a"', '"cwd": ""'))
        self.assertEqual([event.cwd for event in scan.events], ["/a", "/b"])

    def test_an_escaped_character_that_is_not_in_cwd_is_still_passed_unread(self):
        from tabstop.ingest.transcript import may_name_a_folder

        self.assertFalse(may_name_a_folder(b'{"type":"api-request","x":"\\u001b[0m"}'))
        self.assertTrue(may_name_a_folder(b'{"type":"api-request","c\\u0077d":1}'))

    def test_a_request_log_line_can_still_give_the_first_timestamp(self):
        scan, _ = scanned(self.LOG, said(0, "2026-11-21T08:00:00Z"))
        self.assertEqual(scan.first_at, "2026-11-21T07:00:00Z")

    def test_a_broken_line_of_any_other_kind_still_stops_the_read(self):
        scan, _ = scanned(said(0), '{"type":"user","message":{"cut off', said(1))
        self.assertIn("not valid JSON", scan.error)
        self.assertEqual([event.text for event in scan.events], ["step 0"])


class Parallel(ScopeTest):
    """A read shared between worker processes stores exactly what one process would."""

    def setUp(self):
        super().setUp()
        for number in range(6):
            fake = self.talk(
                self.shop if number % 2 else self.other, f"s{number}", f"w{number}a", f"w{number}b"
            )
            if number == 1:
                deeper = fake.path.parent / fake.path.stem / "subagents" / "agent-a.jsonl"
                deeper.parent.mkdir(parents=True)
                deeper.write_text(fake.path.read_text())

    def store_at(self, name):
        db = connection.connect(self.dir / name)
        self.addCleanup(db.close)
        db.execute("DELETE FROM read_scope")
        scope.add_scope(db, str(self.shop))
        scope.add_scope(db, str(self.other))
        return db

    def contents(self, db):
        """Every table's rows, without row ids and read times: those depend on who wrote first."""
        found = {}
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
            if table.startswith("events_search") or table in ("meta", "read_scope", "scope_state"):
                continue
            names = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]
            kept = [name for name in names if name not in ("id", "seq", "read_at", "at_key")]
            found[table] = sorted(map(tuple, db.execute(f'SELECT {",".join(kept)} FROM "{table}"')))
        return found

    def test_a_shared_read_stores_what_one_process_stores(self):
        alone, shared = self.store_at("alone.db"), self.store_at("shared.db")
        store_reader.read_all(alone, self.root, subagents=True)
        told, used = [], []
        real = parallel.read

        def shared_read(*args):
            used.append(real(*args))
            return used[-1]

        with (
            mock.patch.object(parallel, "PARALLEL_FROM", 0),
            mock.patch.object(parallel, "workers", lambda: 3),
            mock.patch.object(parallel, "read", shared_read),
        ):
            store_reader.read_all(
                shared, self.root, subagents=True, on_progress=lambda *at: told.append(at)
            )
        self.assertEqual(used, [True])
        self.assertEqual(self.contents(shared), self.contents(alone))
        self.assertTrue(self.contents(alone)["event_rows"])
        self.assertEqual(told[-1][0], told[-1][1])
        self.assertEqual([done for done, _ in told], sorted(done for done, _ in told))

    def late_progress(self, delay, wait=5.0, grown=0, short=0, after_close=False):  # noqa: C901
        """Progress lines of a read whose workers' messages each show `delay` seconds late, on a
        clock that only moves when the read waits: `wait` is the read's end wait, `grown` the bytes
        each job reports above what the total counted, `short` the bytes its result reports
        below what it read. With `after_close` the messages still waiting arrive in the drain
        after the read settled (self.closed_at: the progress lines then). No real time decides."""
        import concurrent.futures
        import queue
        import types

        case, clock = self, [0.0]
        settled, self.closed_at, self.delivered_late = [False], None, 0

        class Late(queue.Queue):
            """A queue that shows each message `delay` clock seconds after it was put."""

            def __init__(self):
                super().__init__()
                self.waiting = []

            def put(self, item, *_, **__):
                if item is not None:
                    item += grown  # a file that grew: its workers tell more than the total counted
                self.waiting.append((clock[0] + delay, item))

            def release(self):
                for due, item in [w for w in self.waiting if w[0] <= clock[0]]:
                    self.waiting.remove((due, item))
                    queue.Queue.put(self, item)

            def get(self, block=True, timeout=None):
                del block  # never blocks: an empty get moves the clock instead
                self.release()
                try:
                    return queue.Queue.get(self, False)
                except queue.Empty:
                    clock[0] += timeout or 0.05
                    raise

            def cancel_join_thread(self):
                pass

            def get_nowait(self):
                self.release()
                if settled[0] and after_close:
                    case.delivered_late += len(self.waiting)
                    for _, item in self.waiting:
                        queue.Queue.put(self, item)
                    self.waiting.clear()
                return queue.Queue.get(self, False)

        class Here(concurrent.futures.Executor):
            """Workers in this process: same jobs, same queue protocol, no spawn."""

            def __init__(self, _count, _context, initializer, initargs):
                initializer(*initargs)

            def submit(self, work, *args):
                done = concurrent.futures.Future()
                try:
                    done.set_result(work(*args) + grown - short)
                except BaseException as error:
                    done.set_exception(error)
                return done

            def shutdown(self, wait=True, *, cancel_futures=False):
                pass

        class Context:
            Queue = staticmethod(Late)

        shared = self.store_at(f"late-{delay}-{wait}-{grown}.db")
        told = []
        close = parallel._Capped.close

        def settle(tally):
            settled[0], self.closed_at = True, len(told)
            close(tally)

        with (
            mock.patch.object(parallel._Capped, "close", settle),
            mock.patch.object(parallel, "PARALLEL_FROM", 0),
            mock.patch.object(parallel, "workers", lambda: 3),
            mock.patch.object(parallel, "END_WAIT_SECONDS", wait),
            mock.patch.object(parallel, "time", types.SimpleNamespace(monotonic=lambda: clock[0])),
            mock.patch("multiprocessing.get_context", lambda _name: Context),
            mock.patch("concurrent.futures.ProcessPoolExecutor", Here),
        ):
            store_reader.read_all(
                shared, self.root, subagents=True, on_progress=lambda *at: told.append(at)
            )
        self.elapsed = clock[0]
        return told

    def test_progress_ends_at_the_total_when_a_workers_last_message_arrives_late(self):
        """A worker's queue feeder thread may flush after the worker's job is reported done."""
        told = self.late_progress(0.3, wait=5.0)
        self.assertEqual(told[-1][0], told[-1][1])
        self.assertLess(self.elapsed, 1.0)  # the messages were waited for, not the whole wait

    def test_progress_ends_at_the_total_when_the_wait_for_last_messages_runs_out(self):
        told = self.late_progress(1.5, wait=0.2)
        self.assertEqual(told[-1][0], told[-1][1])
        self.assertEqual([done for done, _ in told], sorted(done for done, _ in told))
        self.assertLessEqual(self.elapsed, 0.2 + 0.05)  # the wait ended when its time ran out
        reached = [at for at, (done, total) in enumerate(told) if done == total]
        self.assertEqual(reached, [len(told) - 1])  # nothing after settling

    def test_a_message_that_arrives_after_the_read_settled_is_not_counted(self):
        told = self.late_progress(1.5, wait=0.2, short=1, after_close=True)
        self.assertGreater(self.delivered_late, 0)  # the messages did arrive, after settling
        self.assertEqual(len(told), self.closed_at)  # and none of them moved the progress
        self.assertLess(told[-1][0], told[-1][1])  # the jobs' own counts said what was missing

    def test_the_end_wait_stops_at_its_deadline_while_messages_keep_arriving(self):
        import types

        clock = [0.0]

        class Endless:
            """A queue that always has another message, each taking 0.01 of clock to get."""

            def get(self, **_):
                return self.get_nowait()

            def get_nowait(self):
                clock[0] += 0.01
                if clock[0] > 10:
                    raise AssertionError("the wait went on past its deadline")
                return 1

        counted = []
        tally = types.SimpleNamespace(moved_by=counted.append)
        with (
            mock.patch.object(parallel, "END_WAIT_SECONDS", 1.0),
            mock.patch.object(parallel, "time", types.SimpleNamespace(monotonic=lambda: clock[0])),
        ):
            parallel._drain(Endless(), tally, owed=3)
            self.assertLessEqual(clock[0], 1.0 + 0.01)
            clock[0] = 0.0
            parallel._drain(Endless(), tally)  # the drains between waits end too
            self.assertLessEqual(clock[0], 1.0 + 0.01)
        self.assertTrue(counted)

    def test_a_job_that_reports_more_than_its_share_does_not_count_another_jobs_bytes(self):
        store = self.store_at("share.db")
        path = next(self.root.rglob("*.jsonl"))
        _, notes, _ = store_reader.unread_bytes(store, path)
        share = notes // 2  # the total counted this much for the job, the file now holds more
        sent = []
        queue = types.SimpleNamespace(put=sent.append)
        with mock.patch.dict(parallel._worker, {"db": store, "sent": queue}):
            moved = parallel._read_one(("notes", path, share, None))
        self.assertEqual(moved, share)
        self.assertEqual(sum(item for item in sent if item is not None), share)

    def test_progress_never_passes_the_total_when_a_file_grew_during_the_read(self):
        for delay, wait in ((1.5, 0.2), (0.0, 5.0)):
            told = self.late_progress(delay, wait=wait, grown=5)
            self.assertTrue(all(done <= total for done, total in told), (delay, told))
            self.assertEqual(told[-1][0], told[-1][1])

    def test_a_read_ends_even_when_a_worker_has_more_progress_than_the_pipe_holds(self):
        """A real spawned pool, whose worker's queue is full when the read stops listening: the
        process must still end. A hang here is killed by the timeout and fails the test."""
        import subprocess
        import sys

        script = (
            "import multiprocessing\n"
            "from concurrent.futures import ProcessPoolExecutor\n"
            "from tabstop.store import parallel\n"
            "if __name__ == '__main__':\n"
            "    context = multiprocessing.get_context('spawn')\n"
            "    sent = context.Queue()\n"
            "    pool = ProcessPoolExecutor(1, context, initializer=parallel._use_queue,\n"
            "                               initargs=(sent,))\n"
            "    pool.submit(parallel.Moved(0, 10**200000).finish).result()\n"
            "    pool.shutdown(wait=False, cancel_futures=True)\n"
            "    print('ended')\n"
        )
        source = str(Path(parallel.__file__).resolve().parents[2])
        env = {**os.environ, "PYTHONPATH": source}
        try:
            done = subprocess.run(
                [sys.executable, "-c", script],
                env=env,
                cwd=source,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            self.fail("the read's process did not end: a worker waits on a full queue")
        self.assertEqual(done.stdout.strip(), "ended", done.stderr)

    def test_a_system_that_cannot_start_workers_reads_in_one_process(self):
        alone, fallback = self.store_at("alone.db"), self.store_at("fallback.db")
        store_reader.read_all(alone, self.root)
        with (
            mock.patch.object(parallel, "PARALLEL_FROM", 0),
            mock.patch.object(parallel, "workers", lambda: 3),
            mock.patch("multiprocessing.get_context", side_effect=OSError("no semaphores here")),
        ):
            store_reader.read_all(fallback, self.root)
        self.assertEqual(self.contents(fallback), self.contents(alone))

    def test_a_worker_that_dies_leaves_the_rest_to_one_process(self):
        import multiprocessing
        import os
        import signal

        alone, broken = self.store_at("alone.db"), self.store_at("broken.db")
        store_reader.read_all(alone, self.root, subagents=True)
        real, killed = parallel._drain, []

        def kill_one(*args):
            for child in multiprocessing.active_children():
                if not killed:
                    os.kill(child.pid, signal.SIGKILL)
                    killed.append(child.pid)
            return real(*args)

        with (
            mock.patch.object(parallel, "PARALLEL_FROM", 0),
            mock.patch.object(parallel, "workers", lambda: 3),
            mock.patch.object(parallel, "_drain", kill_one),
        ):
            store_reader.read_all(broken, self.root, subagents=True)
        self.assertTrue(killed)
        self.assertEqual(self.contents(broken), self.contents(alone))

    def test_a_small_read_never_starts_workers(self):
        db = self.store_at("small.db")
        with mock.patch.object(parallel, "read", side_effect=AssertionError("started workers")):
            store_reader.read_all(db, self.root)
        self.assertTrue(db.execute("SELECT count(*) FROM event_rows").fetchone()[0])


class NewStore(unittest.TestCase):
    """The repairs for stores an older Tabstop read are never due on a store this one made."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_a_new_store_starts_with_every_repair_done(self):
        from tabstop.store import meta

        db = connection.connect(self.dir / "new.db")
        self.addCleanup(db.close)
        self.assertEqual([meta.meta_value(db, mark) for mark in meta.REPAIRS], [1, 1, 1, 1])

    def test_a_store_an_older_tabstop_made_still_has_its_repairs_due(self):
        import schema9_db
        from tabstop.store import meta

        schema9_db.connect(self.dir / "old.db").close()
        db = connection.connect(self.dir / "old.db")
        self.addCleanup(db.close)
        self.assertNotEqual(meta.meta_value(db, meta.REPAIRS[-1]), 1)


class Background(ScopeTest):
    """The background reader reads first, and a command follows it rather than racing it."""

    def setUp(self):
        super().setUp()
        self.db = connection.connect(self.dir / "unit.db")
        self.addCleanup(self.db.close)

    def test_a_command_follows_a_busy_reader_and_reads_what_is_left_when_it_finishes(self):
        from tabstop.ingest import reader
        from tabstop.store import meta

        meta.set_meta(self.db, reader.CATCHING_UP, 1)
        backlog = iter([900, 600, 300, 0])
        shown = []

        def nap(_):
            left = next(backlog)
            meta.set_meta(self.db, "backlog", left)
            if left == 0:
                meta.set_meta(self.db, reader.CATCHING_UP, 0)

        meta.set_meta(self.db, "backlog", 1000)
        with mock.patch.object(reader, "running", lambda: True):
            reader.follow(self.db, lambda *at: shown.append(at), nap=nap)
        self.assertEqual(shown, [(0, 1000), (100, 1000), (400, 1000), (700, 1000)])

    def test_a_command_stops_following_a_reader_that_stopped_moving(self):
        from tabstop.ingest import reader
        from tabstop.store import meta

        meta.set_meta(self.db, reader.CATCHING_UP, 1)
        meta.set_meta(self.db, "backlog", 500)
        now = [0.0]
        naps = []

        def nap(seconds):
            naps.append(seconds)
            now[0] += 5

        with mock.patch.object(reader, "running", lambda: True):
            reader.follow(self.db, lambda *_: None, clock=lambda: now[0], nap=nap)
        self.assertEqual(len(naps), reader.STALL_SECONDS // 5 + 1)

    def test_a_command_never_waits_for_a_reader_that_is_not_catching_up(self):
        from tabstop.ingest import reader
        from tabstop.store import meta

        meta.set_meta(self.db, reader.CATCHING_UP, 0)
        with mock.patch.object(reader, "running", lambda: True):
            reader.follow(self.db, lambda *_: None, nap=lambda _: self.fail("waited"))
        meta.set_meta(self.db, reader.CATCHING_UP, 1)  # left by a reader that was killed
        with mock.patch.object(reader, "running", lambda: False):
            reader.follow(self.db, lambda *_: None, nap=lambda _: self.fail("waited"))

    def test_a_catch_up_reads_both_passes_and_says_when_it_is_done(self):
        from tabstop.ingest import reader
        from tabstop.store import meta

        self.talk(self.shop, "s1", "alpha", "beta")
        self.db.execute("DELETE FROM read_scope")
        scope.add_scope(self.db, str(self.shop))
        with mock.patch("tabstop.hooks.catchup.transcripts_root", lambda: self.root):
            reader.catch_up(self.db)
        self.assertEqual(meta.meta_value(self.db, reader.CATCHING_UP), 0)
        self.assertEqual(meta.meta_value(self.db, "backlog"), 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM sources").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agent_cursors").fetchone()[0], 1)

    @unittest.skipIf(sys.platform == "win32", "process priority is read the Unix way")
    def test_background_workers_run_at_low_priority(self):
        import multiprocessing
        import os

        self.talk(self.shop, "s1", "alpha")
        self.talk(self.shop, "s2", "beta")
        self.db.execute("DELETE FROM read_scope")
        scope.add_scope(self.db, str(self.shop))
        real, seen = parallel._drain, []

        def look(*args):
            seen.extend(
                os.getpriority(os.PRIO_PROCESS, child.pid)
                for child in multiprocessing.active_children()
            )
            return real(*args)

        with (
            mock.patch.object(parallel, "PARALLEL_FROM", 0),
            mock.patch.object(parallel, "workers", lambda: 2),
            mock.patch.object(parallel, "_drain", look),
        ):
            store_reader.read_all(self.db, self.root, gentle=True)
        mine = os.getpriority(os.PRIO_PROCESS, 0)
        self.assertTrue(seen)
        # a worker just started may not have lowered itself yet, but one that took a job has
        self.assertGreaterEqual(max(seen), min(mine + 10, 19), seen)

    def test_a_lock_holder_clears_the_mark_of_a_reader_killed_while_catching_up(self):
        import os

        from tabstop.cli import main
        from tabstop.ingest import reader
        from tabstop.store import meta

        meta.set_meta(self.db, reader.CATCHING_UP, 1)
        with (
            mock.patch.dict(os.environ, {"TABSTOP_DB": str(self.dir / "unit.db")}),
            mock.patch.object(main.scope, "scope_folders", return_value=["/somewhere"]),
            mock.patch.object(main.store_reader, "read_all"),
            mock.patch.object(main, "run_command"),
            mock.patch("tabstop.store.codex_store.read_all", return_value=[]),
            mock.patch("tabstop.cli.commands.status.first_run_line"),
        ):
            main.run_with_store("todo", None, False)
        self.assertEqual(meta.meta_value(self.db, reader.CATCHING_UP), 0)

    def test_a_rebuild_that_fails_to_clear_the_mark_lets_go_of_the_lock(self):
        import os
        import sqlite3

        from tabstop.ingest import reader

        with (
            mock.patch.object(reader, "not_catching_up", side_effect=sqlite3.OperationalError("x")),
            self.assertRaises(sqlite3.OperationalError),
        ):
            store_reader.rebuild(self.db, self.root, force=True)
        lock = reader.try_lock(self.db)
        self.assertIsNotNone(lock)
        os.close(lock)

    def test_a_run_batch_another_process_stored_first_is_left_to_it(self):
        from tabstop.store import runpass

        fake = self.talk(self.shop, "s1", *[f"word{number} " * 40 for number in range(300)])
        self.db.execute("DELETE FROM read_scope")
        scope.add_scope(self.db, str(self.shop))
        other = connection.connect(self.dir / "unit.db")
        self.addCleanup(other.close)
        real_scan, real_keep, raced, stored = runpass.scan_claude, runpass.keep, [], []

        def scan_then_race(*args, **kwargs):
            found = real_scan(*args, **kwargs)
            if not raced:
                raced.append(True)
                runpass.read_runs(other, fake.path)  # the other process reads the whole file
            return found

        def keeping(db, *args):
            done = real_keep(db, *args)
            stored.append(
                db.execute(
                    "SELECT read_to FROM agent_cursors WHERE path = ?", (str(fake.path),)
                ).fetchone()[0]
            )
            return done

        size = fake.path.stat().st_size
        with (
            mock.patch.object(runpass, "BATCH_BYTES", size // 4),
            mock.patch.object(runpass, "scan_claude", scan_then_race),
            mock.patch.object(runpass, "keep", keeping),
        ):
            runpass.read_runs(self.db, fake.path)
        self.assertEqual(stored, sorted(stored), "a cursor went back")
        self.assertEqual(stored[-1], size)

    def test_a_command_holds_the_reader_lock_while_it_reads_transcripts(self):
        import os

        from tabstop.cli import main
        from tabstop.ingest import reader

        held = []

        def read(db, *_args, **_kwargs):
            lock = reader.try_lock(db)
            held.append(lock is None)
            if lock is not None:
                os.close(lock)

        with (
            mock.patch.dict(os.environ, {"TABSTOP_DB": str(self.dir / "unit.db")}),
            mock.patch.object(main.scope, "scope_folders", return_value=["/somewhere"]),
            mock.patch.object(main.store_reader, "read_all", side_effect=read),
            mock.patch.object(main, "run_command"),
            mock.patch("tabstop.store.codex_store.read_all", return_value=[]),
            mock.patch("tabstop.cli.commands.status.first_run_line"),
        ):
            main.run_with_store("todo", None, False)
        self.assertEqual(
            held, [True, False]
        )  # the transcripts, then the imports after it is let go

    @unittest.skipIf(sys.platform == "win32", "the test waits on the lock with flock")
    def test_install_reads_past_sessions_before_any_session_starts(self):
        import fcntl
        import time

        self.talk(self.shop, "s1", "alpha")
        env = {key: value for key, value in self.env.items() if key != "TABSTOP_READER"}
        with mock.patch.dict(self.env, env, clear=True):
            self.assertEqual(self.run_tabstop("install", str(self.shop), tty=True).returncode, 0)
        deadline, found = time.monotonic() + 30, 0
        while time.monotonic() < deadline and not found:
            time.sleep(0.1)
            found = self.store("SELECT count(*) FROM sources")[0][0]
        with Path(f"{self.db_path}.reader.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # the reader is done before the folder is removed
        self.assertEqual(self.store("SELECT count(*) FROM sources")[0][0], 1)


class UpgradeHistory(ScopeTest):
    """After an update queues every past session to be read again, a command reads only what is new
    and leaves that history to the background reader, which reads it after what is new. A queued
    file outside the scope leaves the queue, keeping nothing that would stop a later full read."""

    def setUp(self):
        super().setUp()
        self.db = connection.connect(self.dir / "unit.db")
        self.addCleanup(self.db.close)
        self.db.execute("DELETE FROM read_scope")
        scope.add_scope(self.db, str(self.shop))
        scope.add_scope(self.db, str(self.other))
        self.mine = self.talk(self.shop, "s1", "alpha", "beta")
        self.theirs = self.talk(self.other, "s2", "gamma")
        self.mine_sub = self.subagent(self.mine)
        self.theirs_sub = self.subagent(self.theirs)
        store_reader.read_all(self.db, self.root, subagents=True)
        scope.remove_scope(self.db, str(self.other))
        self.db.execute("DELETE FROM agent_cursors")  # an older Tabstop kept no agent history
        for path in (self.mine.path, self.mine_sub, self.theirs.path, self.theirs_sub):
            self.db.execute(
                "INSERT INTO agent_replay (path, size) VALUES (?, ?)",
                (str(path), path.stat().st_size),
            )
        self.db.commit()

    def subagent(self, fake):
        deeper = fake.path.parent / fake.path.stem / "subagents" / "agent-a.jsonl"
        deeper.parent.mkdir(parents=True)
        deeper.write_text(fake.path.read_text())
        return deeper

    def cursor(self, table, path):
        row = self.db.execute(
            f"SELECT read_to FROM {table} WHERE path = ?", (str(path),)
        ).fetchone()
        return row[0] if row else None

    def queued(self):
        return sorted(Path(row[0]).name for row in self.db.execute("SELECT path FROM agent_replay"))

    def test_a_command_read_takes_what_is_new_and_leaves_the_queued_history(self):
        sub_before = self.cursor("test_cursors", self.mine_sub)
        self.mine.typed("delta please")
        self.mine.ai("tabstop open: delta later")
        store_reader.read_all(self.db, self.root, subagents=True, replays=False)
        self.assertEqual(self.cursor("sources", self.mine.path), self.mine.path.stat().st_size)
        self.assertIsNone(self.cursor("agent_cursors", self.mine.path))
        self.assertEqual(self.cursor("test_cursors", self.mine_sub), sub_before)
        self.assertEqual(self.queued(), ["agent-a.jsonl", "s1.jsonl"])
        self.assertGreater(store_reader.history_left(self.db), 0)

    def test_a_shared_read_leaves_the_queued_history_too(self):
        sub_before = self.cursor("test_cursors", self.mine_sub)
        used, real = [], parallel.read

        def shared_read(*args):
            used.append(real(*args))
            return used[-1]

        with (
            mock.patch.object(parallel, "PARALLEL_FROM", 0),
            mock.patch.object(parallel, "workers", lambda: 3),
            mock.patch.object(parallel, "read", shared_read),
        ):
            store_reader.read_all(self.db, self.root, subagents=True, replays=False)
            self.assertIsNone(self.cursor("agent_cursors", self.mine.path))
            self.assertEqual(self.cursor("test_cursors", self.mine_sub), sub_before)
            store_reader.read_all(self.db, self.root, subagents=True)
        self.assertEqual(used, [True, True])
        self.assertEqual(
            self.cursor("agent_cursors", self.mine.path), self.mine.path.stat().st_size
        )
        self.assertEqual(self.queued(), [])

    def test_a_queue_of_empty_files_is_still_history_left(self):
        self.db.execute("UPDATE agent_replay SET size = 0")
        self.db.commit()
        self.assertGreater(store_reader.history_left(self.db), 0)

    def test_a_session_started_after_the_update_is_read_whole_by_a_command(self):
        fresh = self.talk(self.shop, "s3", "epsilon")
        store_reader.read_all(self.db, self.root, replays=False)
        self.assertEqual(self.cursor("agent_cursors", fresh.path), fresh.path.stat().st_size)

    def test_a_full_read_then_reads_the_history_and_empties_the_queue(self):
        store_reader.read_all(self.db, self.root, subagents=True, replays=False)
        store_reader.read_all(self.db, self.root, subagents=True)
        self.assertEqual(
            self.cursor("agent_cursors", self.mine.path), self.mine.path.stat().st_size
        )
        self.assertEqual(self.queued(), [])
        self.assertEqual(store_reader.history_left(self.db), 0)

    def test_a_queued_file_outside_the_scope_leaves_the_queue_and_is_read_whole_if_it_returns(self):
        store_reader.read_all(self.db, self.root, subagents=True, replays=False)
        self.assertNotIn("s2.jsonl", self.queued())
        self.assertIsNone(self.cursor("test_cursors", self.theirs_sub))
        scope.add_scope(self.db, str(self.other))
        store_reader.read_all(self.db, self.root, subagents=True)
        self.assertEqual(
            self.cursor("agent_cursors", self.theirs.path), self.theirs.path.stat().st_size
        )
        self.assertEqual(
            self.cursor("test_cursors", self.theirs_sub), self.theirs_sub.stat().st_size
        )

    def test_a_queued_subagent_that_worked_outside_the_scope_leaves_the_queue(self):
        from tabstop.store import runmeta

        elsewhere = self.mine.path.parent / "s1" / "subagents" / "agent-b.jsonl"
        elsewhere.write_text(self.mine.path.read_text())
        Path(runmeta.meta_name(elsewhere)).write_text(json.dumps({"worktreePath": str(self.other)}))
        self.db.execute(
            "INSERT INTO agent_replay (path, size) VALUES (?, ?)",
            (str(elsewhere), elsewhere.stat().st_size),
        )
        self.db.commit()
        store_reader.read_all(self.db, self.root, subagents=True)
        self.assertEqual(self.queued(), [])
        self.assertEqual(store_reader.history_left(self.db), 0)

    def test_the_background_reads_what_is_new_before_the_history(self):
        from tabstop.ingest import reader
        from tabstop.store import meta

        calls = []

        imports = self.dir / "imports"

        def read_all(db, root, **kwargs):
            calls.append(
                (root.name, kwargs.get("replays", True), meta.meta_value(db, reader.CATCHING_UP))
            )

        with (
            mock.patch.object(reader.reader, "read_all", read_all),
            mock.patch("tabstop.hooks.catchup.transcripts_root", lambda: self.root),
            mock.patch("tabstop.hooks.catchup.imports_root", lambda: imports),
        ):
            reader.catch_up(self.db)
        self.assertEqual(
            calls,
            [
                (self.root.name, False, reader.NEW_FIRST),
                ("imports", False, reader.NEW_FIRST),
                (self.root.name, True, reader.HISTORY),
                ("imports", True, reader.HISTORY),
            ],
        )
        self.assertEqual(meta.meta_value(self.db, reader.CATCHING_UP), 0)

    def test_a_command_stops_following_once_only_the_history_is_left(self):
        from tabstop.ingest import reader
        from tabstop.store import meta

        meta.set_meta(self.db, reader.CATCHING_UP, reader.HISTORY)
        with mock.patch.object(reader, "running", lambda: True):
            reader.follow(self.db, lambda *_: None, nap=lambda _: self.fail("waited"))
            naps = []

            def nap(_):
                naps.append(1)
                meta.set_meta(self.db, reader.CATCHING_UP, 0)

            reader.follow(self.db, lambda *_: None, nap=nap, history=True)
        self.assertEqual(naps, [1])

    def test_a_lock_holder_clears_a_history_mark_a_killed_reader_left(self):
        from tabstop.ingest import reader
        from tabstop.store import meta

        meta.set_meta(self.db, reader.CATCHING_UP, reader.HISTORY)
        reader.not_catching_up(self.db)
        self.assertEqual(meta.meta_value(self.db, reader.CATCHING_UP), 0)

    def command(self, name, left):
        import io
        import os

        from tabstop.cli import main
        from tabstop.ingest import reader

        reads, started, err = [], [], io.StringIO()

        def start(_program):
            lock = reader.try_lock(self.db)
            started.append(lock is not None)  # started only after the command let go of the lock
            if lock is not None:
                os.close(lock)
            return True

        with (
            mock.patch.dict(os.environ, {"TABSTOP_DB": str(self.dir / "unit.db")}),
            mock.patch.object(main.scope, "scope_folders", return_value=["/somewhere"]),
            mock.patch.object(
                main.store_reader, "read_all", side_effect=lambda *_, **k: reads.append(k)
            ),
            mock.patch.object(main.store_reader, "history_left", return_value=left),
            mock.patch.object(reader, "start", start),
            mock.patch.object(main, "run_command"),
            mock.patch("tabstop.store.codex_store.read_all", return_value=[]),
            mock.patch("tabstop.cli.commands.status.first_run_line"),
            mock.patch("sys.stderr", err),
        ):
            main.run_with_store(name, None, False)
        self.assertEqual(len(reads), 2)  # the transcripts, then the imports, both alike
        for key in ("replays", "subagents"):
            self.assertEqual(reads[0].get(key), reads[1].get(key), key)
        return reads[0].get("replays", True), started, err.getvalue()

    def test_a_command_after_an_update_does_not_wait_for_the_history(self):
        replays, started, said = self.command("overview", 1_300_000_000)
        self.assertFalse(replays)
        self.assertEqual(started, [True])
        self.assertIn("about 1.2 GB", said)
        self.assertIn("background", said)

    def test_agents_and_check_still_read_the_whole_history_first(self):
        for name in ("agents", "check"):
            with self.subTest(name=name):
                replays, started, said = self.command(name, 0)
                self.assertTrue(replays)
                self.assertEqual(started, [])
                self.assertEqual(said, "")

    def test_a_command_with_no_history_left_says_nothing_and_starts_nothing(self):
        _, started, said = self.command("todo", 0)
        self.assertEqual(started, [])
        self.assertEqual(said, "")


if __name__ == "__main__":
    unittest.main()

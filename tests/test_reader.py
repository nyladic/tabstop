"""The background reader, and the hook that reads only its own session."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import contextlib
import io
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tabstop.store.schema import SCHEMA_VERSION as CURRENT_SCHEMA

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake as helpers
import tabstop.hooks.guard as tabstop_guard
import tabstop.hooks.session as tabstop_session
import tabstop.ingest.reader as tabstop_reader
from fake import FakeSession
from tabstop.core import readdelta, readtypes
from tabstop.core import view as tabstop_view
from tabstop.hooks import catchup, prompt, session
from tabstop.ingest import transcript
from tabstop.render import card as render_card
from tabstop.store import (
    actions,
    batch,
    connection,
    errors,
    ingest,
    meta,
    migrations,
    reader,
    schema,
    scope,
    states,
)

RECENT = datetime.now(timezone.utc) - timedelta(hours=3)


def chat(fake, turns, size=0):
    for number in range(turns):
        fake.typed(f"question {number}")
        fake.ai(
            f"Done {number}. "
            + "x" * size
            + f"\ntabstop decided: choice {number}, because reason {number}."
        )


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tabstop-reader-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        env = mock.patch.dict(
            os.environ,
            {
                "TABSTOP_TRANSCRIPTS": str(self.root),
                "TABSTOP_DB": str(self.dir / "a.db"),
                "TABSTOP_READER": "off",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        helpers.seed(self.dir / "a.db")

    def store(self, name="a.db"):
        db = connection.connect(self.dir / name)
        self.addCleanup(db.close)
        return db

    def fake(self, name="s1", cwd="/work/alpha", at=RECENT, folder="proj"):
        return FakeSession(self.root, name, cwd=cwd, at=at, folder=folder)

    @contextlib.contextmanager
    def small(self, size=1500):
        with (
            mock.patch("tabstop.store.sources.BATCH_BYTES", size),
            mock.patch("tabstop.store.batch.BATCH_BYTES", size),
        ):
            yield

    def run_hook(self, **data):
        out = io.StringIO()
        with redirect_stdout(out):
            session.hook(json.dumps(data))
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]

    def full_dump(self, name):
        db = self.store(name)
        reader.read_all(db, self.root)
        return helpers.dump(db)


class OwnSession(ReaderTest):
    def test_a_hook_reads_only_its_own_new_bytes_inside_its_deadline_with_a_huge_backlog(self):
        own = self.fake("own")
        chat(own, 5)
        line = (
            json.dumps(
                {
                    "type": "user",
                    "cwd": "/work/beta",
                    "turnOrigin": "human",
                    "timestamp": "2026-11-01T10:00:00Z",
                    "message": {"role": "user", "content": "x" * 200},
                }
            )
            + "\n"
        )
        big = self.root / "other" / "big.jsonl"
        big.parent.mkdir()
        big.write_text(line * 40_000)
        for number in range(30):
            chat(self.fake(f"o{number}", folder="many"), 3)
        began = time.monotonic()
        context = self.run_hook(cwd="/work/alpha", session_id="own", transcript_path=str(own.path))
        self.assertLess(time.monotonic() - began, session.HOOK_SECONDS)
        self.assertIn("choice 4", context)
        db = self.store()
        self.assertEqual(
            [row["path"] for row in db.execute("SELECT path FROM sources")], [str(own.path)]
        )
        chat(own, 1)
        self.run_hook(cwd="/work/alpha", session_id="own", transcript_path=str(own.path))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], 6)

    def test_without_a_transcript_path_it_reads_nothing_and_says_so(self):
        chat(self.fake("own"), 2)
        context = self.run_hook(cwd="/work/alpha", session_id="own")
        self.assertIn("read nothing", context)
        self.assertEqual(self.store().execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)

    def test_a_long_session_id_is_kept_whole_in_the_mismatch_problem(self):
        own = self.fake("stem")
        chat(own, 2)
        named = "named-" + "x" * 150
        self.run_hook(cwd="/work/alpha", session_id=named, transcript_path=str(own.path))
        detail = self.store().execute("SELECT detail FROM problems").fetchone()[0]
        self.assertIn(named, detail)
        self.assertNotIn("…", detail)

    def test_a_session_id_that_differs_from_the_file_adds_a_problem_and_no_second_identity(self):
        own = self.fake("stem")
        chat(own, 2)
        self.run_hook(cwd="/work/alpha", session_id="other-id", transcript_path=str(own.path))
        db = self.store()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)
        problem = db.execute("SELECT session, kind FROM problems").fetchall()
        self.assertEqual([tuple(row) for row in problem], [("stem", "session-mismatch")])
        tabstop_reader.sweeps(db)
        self.assertEqual({row[0] for row in db.execute("SELECT session FROM event_rows")}, {"stem"})
        for table in ("sources", "event_rows", "note_rows", "work", "problems"):
            self.assertEqual(
                db.execute(f"SELECT COUNT(*) FROM {table} WHERE session = 'other-id'").fetchone()[
                    0
                ],
                0,
                table,
            )


class Starting(ReaderTest):
    def test_one_reader_starts_a_second_start_waits_on_the_lock_and_a_failed_start_changes_nothing(
        self,
    ):
        own = self.fake("own")
        chat(own, 1)
        data = {"cwd": "/work/alpha", "session_id": "own", "transcript_path": str(own.path)}
        with (
            mock.patch.dict(os.environ, {"TABSTOP_READER": "on"}),
            mock.patch.object(tabstop_reader.subprocess, "Popen") as popen,
        ):
            self.run_hook(**data)
            self.assertEqual(popen.call_count, 1)
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            held = tabstop_reader.try_lock()
            self.assertIsNotNone(held)
            self.assertIsNone(tabstop_reader.try_lock())
            context = self.run_hook(**data)
            self.assertEqual(popen.call_count, 1)
            self.assertIn("reading history in the background", context)
            os.close(held)
            popen.side_effect = OSError("no fork")
            context = self.run_hook(**data)
            self.assertIn("choice 0", context)
            self.assertNotIn("could not load", context)

    def test_the_reader_leaves_when_nothing_is_pending_and_a_second_reader_does_nothing(self):
        chat(self.fake("a"), 2)
        held = tabstop_reader.try_lock()
        self.assertEqual(tabstop_reader.run(), 0)
        self.assertEqual(self.store().execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)
        os.close(held)
        self.assertEqual(tabstop_reader.run(), 0)
        db = self.store()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 1)
        self.assertEqual(meta.meta_value(db, "backlog"), 0)
        self.assertFalse(tabstop_reader.running())


class Batches(ReaderTest):
    def test_a_reader_killed_mid_batch_resumes_with_nothing_lost_or_doubled(self):
        fake = self.fake("s1")
        chat(fake, 30)
        expected = self.full_dump("whole.db")
        db = self.store("killed.db")
        real, calls = ingest.store_event, [0]

        def killed(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 50:
                raise SystemExit("killed")
            return real(*args, **kwargs)

        with (
            self.small(),
            mock.patch("tabstop.store.batch.store_event", killed),
            self.assertRaises(SystemExit),
        ):
            reader.read_file(db, fake.path)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0] % 2, 0)
        self.assertFalse(db.in_transaction)
        resumed = self.store("killed.db")
        with self.small():
            reader.read_file(resumed, fake.path)
        self.assertEqual(helpers.dump(resumed), expected)

    def test_format_counters_survive_a_kill_so_an_originless_file_is_still_rejected(self):
        fake = self.fake("s1")
        for number in range(9):
            fake.typed(f"pasted {number} " + "x" * 20, origin=None)
        db = self.store()
        _real, calls = ingest.store_event, [0]
        with self.small(500):
            real_commit = batch.commit_batch

            def kill_third(*args, **kwargs):
                calls[0] += 1
                if calls[0] == 3:
                    raise SystemExit("killed")
                return real_commit(*args, **kwargs)

            with (
                mock.patch("tabstop.store.reader.commit_batch", kill_third),
                self.assertRaises(SystemExit),
            ):
                reader.read_file(db, fake.path)
            row = db.execute("SELECT n_user_texts, from_start, error FROM sources").fetchone()
            self.assertGreater(row["n_user_texts"], 0)
            self.assertEqual((row["from_start"], row["error"]), (1, ""))
            reader.read_file(self.store(), fake.path)
        self.assertIn(
            "unknown transcript format", db.execute("SELECT error FROM sources").fetchone()[0]
        )

    def test_a_sweep_stops_at_the_size_snapshot_so_one_growing_file_cannot_starve_the_others(self):
        grower, other = self.fake("a-grower", folder="p1"), self.fake("b-other", folder="p2")
        chat(grower, 6)
        chat(other, 6)
        os.utime(other.path, ns=(1, 1))
        first = grower.path.stat().st_size
        real, calls, grown = transcript.scan_claude, [], [0]

        def scan(path, *args, **kwargs):
            calls.append((path.stem, kwargs.get("stop", args[8] if len(args) > 8 else None)))
            if path.stem == "a-grower" and grown[0] < 4:
                grown[0] += 1
                grower.typed(f"more {grown[0]}")
            return real(path, *args, **kwargs)

        db = self.store()
        with self.small(), mock.patch("tabstop.store.batch.scan_claude", scan):
            tabstop_reader.sweeps(db)
        before_other = calls[
            : next(index for index, call in enumerate(calls) if call[0] == "b-other")
        ]
        self.assertTrue(before_other)
        self.assertEqual({stop for name, stop in before_other}, {first})
        sizes = {
            row["session"]: row["read_to"]
            for row in db.execute("SELECT session, read_to FROM sources")
        }
        self.assertEqual(sizes["a-grower"], grower.path.stat().st_size)
        self.assertEqual(sizes["b-other"], other.path.stat().st_size)


class Verification(ReaderTest):
    def test_unverified_sampled_reads_are_cleared_by_the_full_check_and_an_interior_rewrite_is_reported(  # noqa: E501
        self,
    ):
        fake = self.fake("s1")
        chat(fake, 400, size=400)
        db = self.store()
        reader.read_file(db, fake.path, mode="full")
        self.assertEqual(db.execute("SELECT unverified FROM sources").fetchone()[0], 0)
        data = bytearray(fake.path.read_bytes())
        at = data.index(b"x" * 50, 100_000)
        data[at] = ord("y")
        fake.path.write_bytes(bytes(data))
        chat(fake, 2)
        reader.read_batch(db, fake.path, state={}, mode="sample")
        row = db.execute("SELECT unverified, verified_to, read_to FROM sources").fetchone()
        self.assertEqual(row["unverified"], 1)
        self.assertLess(row["verified_to"], row["read_to"])
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM problems WHERE kind = 'rewritten'").fetchone()[0], 0
        )
        tabstop_reader.sweeps(db)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM problems WHERE kind = 'rewritten'").fetchone()[0], 1
        )
        row = db.execute("SELECT unverified, verified_to, read_to FROM sources").fetchone()
        self.assertEqual((row["unverified"], row["verified_to"]), (0, row["read_to"]))

    def test_a_clean_sampled_read_is_cleared_without_a_warning(self):
        fake = self.fake("s1")
        chat(fake, 4)
        db = self.store()
        reader.read_batch(db, fake.path, state={}, mode="sample")
        self.assertEqual(db.execute("SELECT unverified FROM sources").fetchone()[0], 1)
        tabstop_reader.sweeps(db)
        self.assertEqual(db.execute("SELECT unverified FROM sources").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM problems").fetchone()[0], 0)


class Format(ReaderTest):
    def test_five_originless_prompts_in_the_first_batch_do_not_reject_a_file_with_prompts_later(
        self,
    ):
        fake = self.fake("s1")
        for number in range(9):
            fake.typed(f"pasted {number} " + "x" * 20, origin=None)
        fake.typed("a real prompt")
        fake.ai("tabstop decided: later batches count, because the format is judged at the end.")
        db = self.store()
        with self.small(1500):
            reader.read_file(db, fake.path)
        self.assertEqual(
            db.execute("SELECT error, read_to FROM sources").fetchone()[:],
            ("", fake.path.stat().st_size),
        )
        self.assertEqual(db.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)

    def test_the_scanner_stops_on_the_deadline_inside_a_batch(self):
        fake = self.fake("s1")
        chat(fake, 80)
        with self.assertRaises(transcript.OutOfTime):
            transcript.scan_claude(fake.path, deadline=time.monotonic() - 1)


class Concurrency(ReaderTest):
    def test_hook_writes_are_not_blocked_while_the_reader_hashes_and_parses(self):
        slow, quick = self.fake("slow", folder="p1"), self.fake("quick", folder="p2")
        chat(slow, 5)
        chat(quick, 3)
        entered, release, real = threading.Event(), threading.Event(), transcript.scan_claude

        def scan(path, *args, **kwargs):
            if path.stem == "slow":
                entered.set()
                release.wait(10)
            return real(path, *args, **kwargs)

        def reading():
            reader.read_file(connection.connect(self.dir / "a.db"), slow.path)

        with mock.patch("tabstop.store.batch.scan_claude", scan):
            thread = threading.Thread(target=reading)
            thread.start()
            self.assertTrue(entered.wait(5))
            db = self.store()
            db.execute("PRAGMA busy_timeout = 300")
            began = time.monotonic()
            catchup.read_own(
                db,
                {"transcript_path": str(quick.path), "session_id": "quick"},
                time.monotonic() + 2,
            )
            took = time.monotonic() - began
            stored = db.execute("SELECT COUNT(*) FROM sources WHERE session = 'quick'").fetchone()[
                0
            ]
            release.set()
            thread.join(10)
        self.assertEqual(stored, 1)
        self.assertLess(took, 1)


class Racing(ReaderTest):
    def forked(self):
        original = self.fake("a-original", folder="p1")
        original.typed("go")
        original.ai(
            "Noted.\ntabstop decided: the secret plan is kiwi, because it is ripe.\ntabstop "
            "decided: other plan, because reason."
        )
        shutil.copy(original.path, original.path.parent / "b-fork.jsonl")
        return original, original.path.parent / "b-fork.jsonl"

    def test_erase_forget_and_ignore_during_a_read_drop_nothing_back_in(self):
        original, fork = self.forked()
        db, other = self.store(), self.store("a.db")
        reader.read_file(db, original.path)
        refs = {row["text"]: row["ref"] for row in db.execute("SELECT ref, text FROM note_rows")}
        secret = next(ref for text, ref in refs.items() if "kiwi" in text)
        spare = next(ref for text, ref in refs.items() if "other plan" in text)
        real = transcript.scan_claude

        def scan(path, *args, **kwargs):
            if path == fork:
                actions.erase(other, secret)
                actions.forget(other, spare)
            return real(path, *args, **kwargs)

        with mock.patch("tabstop.store.batch.scan_claude", scan):
            reader.read_file(db, fork)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM event_rows WHERE text LIKE '%kiwi%'").fetchone()[0], 0
        )
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM note_rows WHERE text LIKE '%kiwi%'").fetchone()[0], 0
        )
        self.assertEqual(
            db.execute(
                "SELECT COUNT(*) FROM events_search WHERE events_search MATCH 'kiwi'"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            {
                ref: [event[2] for event in state.events]
                for ref, state in states.action_states(db).items()
            },
            {secret: ["erase"], spare: ["forget"]},
        )
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM event_rows WHERE session = 'b-fork'").fetchone()[0], 2
        )

    def test_an_ignore_during_a_read_keeps_the_folder_out(self):
        fake = self.fake("s1", cwd=str(self.dir / "private"))
        chat(fake, 3)
        db, other = self.store(), self.store()
        real = transcript.scan_claude

        def scan(path, *args, **kwargs):
            scope.ignore(other, str(self.dir / "private")) if (
                self.dir / "private"
            ).exists() else None
            return real(path, *args, **kwargs)

        (self.dir / "private").mkdir()
        with mock.patch("tabstop.store.batch.scan_claude", scan):
            reader.read_file(db, fake.path)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 0)

    def test_a_rebuild_during_a_read_makes_the_batch_prepare_again(self):
        fake = self.fake("s1")
        chat(fake, 20)
        expected = self.full_dump("whole.db")
        db, other = self.store(), self.store()
        real, calls = transcript.scan_claude, []

        def scan(path, *args, **kwargs):
            calls.append(args[0])
            if len(calls) == 2:
                other.execute("UPDATE meta SET value = value + 1 WHERE key = 'rebuild_generation'")
            return real(path, *args, **kwargs)

        with self.small(), mock.patch("tabstop.store.batch.scan_claude", scan):
            reader.read_file(db, fake.path)
        self.assertEqual(
            calls[1], calls[2]
        )  # the second batch was prepared twice, from the same place
        self.assertEqual(helpers.dump(db), expected)

    def test_a_real_rebuild_during_a_read_leaves_the_same_store_as_a_full_read(self):
        fake = self.fake("s1")
        chat(fake, 20)
        expected = self.full_dump("whole.db")
        db, other = self.store(), self.store()
        real, done = transcript.scan_claude, [False]

        def scan(path, *args, **kwargs):
            if not done[0] and args[0] > 0:
                done[0] = True
                reader.rebuild(other, self.root)
            return real(path, *args, **kwargs)

        with self.small(), mock.patch("tabstop.store.batch.scan_claude", scan):
            reader.read_file(db, fake.path)
        self.assertEqual(helpers.dump(db), expected)


class Delivery(ReaderTest):
    def test_a_note_the_reader_loads_late_reaches_an_open_session_once_whatever_its_time(self):
        mine = self.fake("mine")
        mine.typed("hello")
        mine.ai("Hi.")
        theirs = self.fake("theirs", at=RECENT - timedelta(days=2), folder="p2")
        theirs.ai("tabstop decided: the late plan, because it was written earlier.")
        data = {"cwd": "/work/alpha", "session_id": "mine", "transcript_path": str(mine.path)}
        db = self.store()
        self.assertNotIn("late plan", prompt.prompt_context(db, data))
        tabstop_reader.sweeps(db)
        self.assertIn("late plan", prompt.prompt_context(db, data))
        self.assertNotIn("late plan", prompt.prompt_context(db, data))
        other = {**data, "session_id": "mine2"}
        self.assertNotIn("late plan", prompt.prompt_context(db, other))

    def test_every_new_note_and_problem_gets_the_next_number(self):
        chat(self.fake("s1"), 3)
        db = self.store()
        tabstop_reader.sweeps(db)
        numbers = [row[0] for row in db.execute("SELECT seq FROM note_rows ORDER BY seq")]
        self.assertEqual(
            len(numbers),
            3,
            # one global allocator: events, work and notes share it, so numbers rise without being
            # dense
        )
        self.assertEqual(numbers, sorted(set(numbers)))
        self.assertEqual(meta.max_seq(db), max(numbers))


class Upgrade(ReaderTest):
    def test_the_current_schema_upgrades_and_keeps_every_row(self):
        path = self.dir / "old.db"
        raw = sqlite3.connect(path, isolation_level=None)
        for statement in schema.SCHEMA_2.split(";"):
            raw.execute(statement)
        migrations.upgrade(raw)
        migrations.share_search_text(raw)
        raw.execute(
            "INSERT INTO sources VALUES "
            "('/p/s.jsonl','claude','s','/work','p','/work','/work',1,5,'abc',100,100,7,'t','','local','personal',1)"
            if False
            else "INSERT INTO sources (path, tool, session, folder, project, current_root, "
            "current_cwd, turn, inode, head, read_to, seen_size, seen_mtime, read_at, error) "
            "VALUES "
            "('/p/s.jsonl','claude','s','/work','p','/work','/work',1,5,'abc',100,100,7,'t','')"
        )
        raw.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES ('e1','s','p','/work','/work',1,'2026-11-01','ai','reply','hi',0)"
        )
        for position in (0, 1):
            raw.execute(
                "INSERT INTO note_rows (session, event_ref, position, ref, project, named, type, "
                "text, target, at) VALUES ('s','e1',?, ?, 'p','', 'state','x','', '2026-11-01')",
                (position, f"n{position}"),
            )
        raw.execute(
            "INSERT INTO problems (session, event_ref, kind, detail, at) VALUES "
            "('s','e1','k','d','2026-11-01')"
        )
        raw.execute("INSERT INTO actions (ref, at, action) VALUES ('n0','2026-11-01','forget')")
        raw.execute("PRAGMA user_version = 4")
        raw.close()
        db = connection.connect(path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
        counts = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("sources", "event_rows", "note_rows", "problems", "actions")
        }
        self.assertEqual(
            counts, {"sources": 1, "event_rows": 1, "note_rows": 2, "problems": 1, "actions": 1}
        )
        self.assertEqual(
            db.execute("SELECT verified_to, unverified, head FROM sources").fetchone()[:],
            (100, 0, "abc"),
        )
        self.assertEqual(
            len(
                {
                    row[0]
                    for row in db.execute(
                        "SELECT seq FROM note_rows UNION SELECT seq FROM problems"
                    )
                }
            ),
            3,
        )
        self.assertEqual(meta.max_seq(db), 3)
        self.assertEqual(meta.meta_value(db, "rebuild_generation"), 0)
        tables = {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        self.assertLessEqual({"source_ranges", "seq_keep", "meta", "delivered"}, tables)


class Deadlines(ReaderTest):
    def assertBounded(self, db, began):
        """The contract is the lock wait the write asked SQLite for: the time left (at most 0.4 s),
        never the 3 s store default.
        A wall-clock bound alone only measures how busy the runner is (macOS CI took 1.5 s for a 0.4
        s wait), so that is
        checked as the exact setting, and the elapsed time only has to stay clear of the 3 s
        default."""
        asked = db.execute("PRAGMA busy_timeout").fetchone()[0]
        self.assertTrue(0 < asked <= 400, asked)
        self.assertLess(time.monotonic() - began, 2.5)

    def test_a_hook_connection_never_waits_on_a_lock_past_its_deadline(self):
        db = connection.connect(self.dir / "a.db", wait=30, deadline=time.monotonic() + 0.3)
        asked = db.execute("PRAGMA busy_timeout").fetchone()[0]
        self.assertTrue(0 < asked <= 300, asked)
        db.close()

    def locked(self):
        holder = self.store("a.db")
        holder.execute("BEGIN IMMEDIATE")
        self.addCleanup(lambda: holder.in_transaction and holder.execute("ROLLBACK"))

    def test_a_hook_write_waits_only_for_the_time_left_not_the_store_default(self):
        fake = self.fake("s1")
        chat(fake, 3)
        with (
            mock.patch("tabstop.store.transactions.LOCK_WAIT_MS", 3000),
            mock.patch("tabstop.store.connection.LOCK_WAIT_MS", 3000),
        ):
            db = self.store("a.db")
            self.locked()
            began = time.monotonic()
            result = reader.read_batch(
                db, fake.path, deadline=time.monotonic() + 0.4, state={}, mode="sample"
            )
        self.assertEqual(result, (False, False))
        self.assertBounded(db, began)

    def test_a_mismatch_problem_waits_only_for_the_time_left_too(self):
        fake = self.fake("s1")
        chat(fake, 1)
        with (
            mock.patch("tabstop.store.transactions.LOCK_WAIT_MS", 3000),
            mock.patch("tabstop.store.connection.LOCK_WAIT_MS", 3000),
        ):
            db = self.store("a.db")
            self.locked()
            began = time.monotonic()
            catchup.read_own(
                db,
                {"transcript_path": str(fake.path), "session_id": "other"},
                time.monotonic() + 0.4,
            )
        self.assertBounded(db, began)

    def test_an_expired_deadline_skips_the_write_attempt(self):
        fake = self.fake("s1")
        chat(fake, 3)
        db = self.store()
        self.assertEqual(
            reader.read_batch(
                db, fake.path, deadline=time.monotonic() - 1, state={}, mode="sample"
            ),
            (False, False),
        )
        self.assertEqual(db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)

    def test_a_slow_opening_still_ends_inside_the_hard_limit_with_valid_output(self):
        fake = self.fake("s1")
        chat(fake, 3)
        real = connection.connect

        def slow(*args, **kwargs):
            time.sleep(0.4)
            return real(*args, **kwargs)

        began = time.monotonic()
        with (
            mock.patch.object(connection, "connect", slow),
            mock.patch.object(tabstop_session, "HOOK_SECONDS", 0.3),
        ):
            context = self.run_hook(
                cwd="/work/alpha", session_id="s1", transcript_path=str(fake.path)
            )
        self.assertLess(time.monotonic() - began, 3)
        self.assertIn("tabstop now:", context)

    def test_a_hook_blocked_past_the_hard_limit_still_gets_a_one_line_answer(self):
        fake = self.fake("s1")
        chat(fake, 1)
        left = []
        out = io.StringIO()
        with (
            mock.patch.object(tabstop_session, "HOOK_HARD_SECONDS", 0.2),
            mock.patch.object(tabstop_guard, "leave", left.append),
            mock.patch.object(tabstop_session, "read_own", lambda *_a: time.sleep(0.8) or ""),
            redirect_stdout(out),
        ):
            session.hook(
                json.dumps(
                    {"cwd": "/work/alpha", "session_id": "s1", "transcript_path": str(fake.path)}
                )
            )
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn(
            "ran out of time", json.loads(lines[0])["hookSpecificOutput"]["additionalContext"]
        )
        self.assertEqual(left, [0])


class SampledStart(ReaderTest):
    def test_an_interior_rewrite_after_a_sampled_first_read_is_still_reported(self):
        fake = self.fake("s1")
        chat(fake, 400, size=400)
        db = self.store()
        reader.read_batch(db, fake.path, state={}, mode="sample")
        data = bytearray(fake.path.read_bytes())
        data[data.index(b"x" * 50, 100_000)] = ord("y")
        fake.path.write_bytes(bytes(data))
        chat(fake, 2)
        reader.read_batch(db, fake.path, state={}, mode="sample")
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM problems WHERE kind = 'rewritten'").fetchone()[0], 0
        )
        tabstop_reader.sweeps(db)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM problems WHERE kind = 'rewritten'").fetchone()[0], 1
        )
        self.assertEqual(db.execute("SELECT unverified FROM sources").fetchone()[0], 0)
        found = [
            f
            for f in tabstop_view.view(db, datetime.now(timezone.utc)).findings
            if f.kind == "rewritten"
        ]
        self.assertEqual(len(found), 1)


class Numbers(ReaderTest):
    def test_a_rebuild_keeps_every_number_and_every_session_cursor(self):
        mine = self.fake("mine")
        mine.typed("hi")
        mine.ai("tabstop decided: first plan, because one.")
        db = self.store()
        tabstop_reader.sweeps(db)
        data = {"cwd": "/work/alpha", "session_id": "mine", "transcript_path": str(mine.path)}
        prompt.prompt_context(db, data)
        theirs = self.fake("theirs", folder="p2")
        theirs.ai("tabstop decided: second plan, because two.")
        tabstop_reader.sweeps(db)
        before = {
            tuple(r[:2]): r[2] for r in db.execute("SELECT session, event_ref, seq FROM note_rows")
        }
        cursor = meta.delivered_to(db, "mine")
        reader.rebuild(db, self.root)
        after = {
            tuple(r[:2]): r[2] for r in db.execute("SELECT session, event_ref, seq FROM note_rows")
        }
        self.assertEqual(after, before)
        self.assertEqual(meta.delivered_to(db, "mine"), cursor)
        self.assertIn("second plan", prompt.prompt_context(db, data))
        chat(self.fake("new", folder="p3"), 1)
        tabstop_reader.sweeps(db)
        self.assertGreater(
            db.execute("SELECT MAX(seq) FROM note_rows").fetchone()[0],
            max(before.values()),
            # the global allocator also numbers the new events, so the next note is higher, not the
            # next
            # integer
        )


class Boundary(ReaderTest):
    def test_a_note_committed_while_the_card_renders_is_not_acknowledged_unseen(self):
        mine = self.fake("mine")
        mine.typed("hi")
        mine.ai("Hi.")
        late = self.fake("late", folder="p2")
        late.ai("tabstop decided: the late plan, because it landed mid card.")
        real = render_card.card

        def card(*args, **kwargs):
            tabstop_reader.sweeps(connection.connect(self.dir / "a.db"))
            return real(*args, **kwargs)

        with mock.patch.object(render_card, "card", card):
            self.run_hook(cwd="/work/alpha", session_id="mine", transcript_path=str(mine.path))
        db = self.store()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], 1)
        self.assertLess(meta.delivered_to(db, "mine"), meta.max_seq(db))
        data = {"cwd": "/work/alpha", "session_id": "mine", "transcript_path": str(mine.path)}
        self.assertIn("late plan", prompt.prompt_context(db, data))


class SourceProblems(ReaderTest):
    def test_a_session_mismatch_is_housekeeping_so_the_session_never_hears_of_it_but_it_stays_in_findings(  # noqa: E501
        self,
    ):
        own = self.fake("stem")
        chat(own, 2)
        data = {"cwd": "/work/alpha", "session_id": "other-id", "transcript_path": str(own.path)}
        db = self.store()
        self.assertNotIn("the file name is the identity", prompt.prompt_context(db, data))
        tabstop_reader.sweeps(db)
        kinds = [f.kind for f in tabstop_view.view(db, datetime.now(timezone.utc)).findings]
        self.assertIn("session-mismatch", kinds)


class FirstSize(ReaderTest):
    def test_a_new_store_gives_the_generic_line_and_no_size(
        self,
    ):  # hooks print only the generic line, never a size or count
        chat(self.fake("s1"), 20)
        db = self.store()
        generic = "Tabstop is reading history in the background, so this may be incomplete."
        self.assertEqual(catchup.backlog_line(db, True, time.monotonic() + 5), generic)
        self.assertEqual(catchup.backlog_line(db, True, time.monotonic() - 1), generic)
        self.assertEqual(catchup.backlog_line(db, False), "")


class RebuildMark(ReaderTest):
    def setup_notes(self):
        mine = self.fake("mine")
        mine.typed("hi")
        mine.ai("Hi.")
        db = self.store()
        data = {"cwd": "/work/alpha", "session_id": "mine", "transcript_path": str(mine.path)}
        prompt.prompt_context(db, data)
        theirs = self.fake("theirs", folder="p2")
        theirs.ai("tabstop decided: the pending plan, because it is undelivered.")
        tabstop_reader.sweeps(db)
        return db, data

    def test_while_a_rebuild_runs_hooks_neither_deliver_nor_acknowledge(self):
        db, data = self.setup_notes()
        cursor = meta.delivered_to(db, "mine")
        db.execute("DELETE FROM note_rows")  # what a reader of a half-rebuilt store sees
        meta.set_meta(db, "rebuilding", 1)
        held = tabstop_reader.try_lock()
        self.assertNotIn("pending plan", prompt.prompt_context(db, data))
        self.assertEqual(meta.delivered_to(db, "mine"), cursor)
        self.run_hook(**data)
        self.assertEqual(meta.delivered_to(db, "mine"), cursor)
        os.close(held)

    def test_a_session_start_that_saw_a_rebuild_never_acknowledges_even_if_it_finishes_before_the_check(  # noqa: E501
        self,
    ):
        db, data = self.setup_notes()
        cursor = meta.delivered_to(db, "mine")
        meta.set_meta(db, "rebuilding", 1)
        held = [tabstop_reader.try_lock()]
        real = meta.max_seq

        def top(*args, **kwargs):
            if held:
                meta.set_meta(
                    self.store(), "rebuilding", 0
                )  # the rebuild ends once the snapshot has begun
                os.close(held.pop())
            return real(*args, **kwargs)

        with mock.patch.object(meta, "max_seq", top):
            context = self.run_hook(**data)
        self.assertIn("rebuilding", context)
        self.assertEqual(meta.delivered_to(db, "mine"), cursor)
        self.assertIn("pending plan", prompt.prompt_context(db, data))

    def test_a_rebuild_ending_right_after_the_snapshot_froze_still_blocks_the_acknowledgement(self):
        db, data = self.setup_notes()
        cursor = meta.delivered_to(db, "mine")
        meta.set_meta(db, "rebuilding", 1)
        held = [tabstop_reader.try_lock()]
        real = meta.meta_value

        def meta_value(conn, key):
            result = real(conn, key)
            if (
                held and conn.in_transaction
            ):  # the snapshot has just frozen on this first read; now the rebuild finishes
                meta.set_meta(self.store(), "rebuilding", 0)
                os.close(held.pop())
            return result

        with mock.patch.object(meta, "meta_value", meta_value):
            context = self.run_hook(**data)
        self.assertEqual(held, [])
        self.assertIn("rebuilding", context)
        self.assertEqual(meta.delivered_to(db, "mine"), cursor)
        self.assertIn("pending plan", prompt.prompt_context(db, data))

    def test_a_real_killed_rebuild_keeps_the_mark_until_the_reader_has_brought_the_rows_back(self):
        db, data = self.setup_notes()
        before = {
            tuple(r[:2]): r[2] for r in db.execute("SELECT session, event_ref, seq FROM note_rows")
        }
        cursor = meta.delivered_to(db, "mine")
        script = (
            "import os, signal, sys\nsys.path.insert(0, {!r})\nimport tabstop.store.connection as "
            "d\nimport tabstop.store.reader as r\nfrom pathlib import Path\n"
            "db = d.connect()\nr.read_all = lambda *a, **k: os.kill(os.getpid(), "
            "signal.SIGKILL)\nr.rebuild(db, Path({!r}))\n".format(str(ROOT / "src"), str(self.root))
        )
        killed = subprocess.run([sys.executable, "-c", script], env=os.environ.copy())
        self.assertEqual(killed.returncode, -signal.SIGKILL)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], 0)
        self.assertFalse(tabstop_reader.running())
        self.assertIn("rebuilding", self.run_hook(**data))
        self.assertNotIn("pending plan", prompt.prompt_context(db, data))
        self.assertEqual(meta.delivered_to(db, "mine"), cursor)
        self.assertEqual(meta.meta_value(db, "rebuilding"), 1)
        tabstop_reader.run()
        self.assertEqual(meta.meta_value(db, "rebuilding"), 0)
        self.assertEqual(
            {
                tuple(r[:2]): r[2]
                for r in db.execute("SELECT session, event_ref, seq FROM note_rows")
            },
            before,
        )
        self.assertEqual(db.execute("SELECT COUNT(*) FROM seq_keep").fetchone()[0], 0)
        self.assertEqual(meta.delivered_to(db, "mine"), cursor)
        self.assertIn("pending plan", prompt.prompt_context(db, data))
        self.assertNotIn("pending plan", prompt.prompt_context(db, data))

    def test_a_rebuild_will_not_start_without_the_lock_and_changes_nothing(self):
        db, _ = self.setup_notes()
        before = (
            db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0],
            meta.meta_value(db, "rebuild_generation"),
        )
        held = tabstop_reader.try_lock()
        with self.assertRaises(errors.RebuildBusy):
            reader.rebuild(db, self.root)
        os.close(held)
        self.assertEqual(
            (
                db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0],
                meta.meta_value(db, "rebuild_generation"),
            ),
            before,
        )
        self.assertNotEqual(meta.meta_value(db, "rebuilding"), 1)

    def test_a_rebuild_finishing_during_a_render_does_not_acknowledge_it(self):
        db, data = self.setup_notes()
        cursor = meta.delivered_to(db, "mine")
        other = self.store()

        def changes(*_args, **_kwargs):
            reader.rebuild(other, self.root)
            return readtypes.Rendered("")

        with mock.patch.object(readdelta, "prompt_delta", changes):
            prompt.prompt_context(db, data)
        self.assertEqual(meta.delivered_to(db, "mine"), cursor)
        self.assertIn("pending plan", prompt.prompt_context(db, data))

    def test_a_rebuild_marks_itself_and_clears_the_mark(self):
        db, _ = self.setup_notes()
        seen = []
        real = reader.read_all
        with mock.patch(
            "tabstop.store.reader.read_all",
            lambda *a, **k: (
                seen.append((meta.meta_value(db, "rebuilding"), tabstop_reader.running()))
                or real(*a, **k)
            ),
        ):
            reader.rebuild(db, self.root)
        self.assertEqual(seen, [(1, True)])
        self.assertEqual(meta.meta_value(db, "rebuilding"), 0)
        self.assertFalse(tabstop_reader.running())


class StartProblems(ReaderTest):
    def test_the_session_start_card_does_not_show_a_mismatch_it_records(self):
        own = self.fake("stem")
        chat(own, 2)
        data = {"cwd": "/work/alpha", "session_id": "other-id", "transcript_path": str(own.path)}
        self.assertNotIn("the file name is the identity", self.run_hook(**data))
        db = self.store()
        tabstop_reader.sweeps(db)
        self.assertIn(
            "session-mismatch",
            [f.kind for f in tabstop_view.view(db, datetime.now(timezone.utc)).findings],
        )
        self.assertNotIn("the file name is the identity", prompt.prompt_context(db, data))


if __name__ == "__main__":
    unittest.main()

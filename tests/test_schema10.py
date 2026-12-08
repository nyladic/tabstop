"""Schema 10. A schema-9 store is made by the frozen legacy package, so the fixture is the real old
code."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock
import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import readlib
from readlib import NOW, Case, new, preserves
from tabstop.store.schema import SCHEMA_VERSION as CURRENT_SCHEMA

ROOT = Path(__file__).resolve().parent.parent


def order(n):
    return ",".join(str(i + 1) for i in range(n))


NEW_COLUMNS = {
    "sources": ("first_at", "first_state"),
    "event_rows": ("at_key", "seq"),
    "work": ("seq",),
    "test_runs": ("seq", "changed_seq"),
    "actions": ("seq",),
    "problems": ("src_path", "cwd", "prov"),
}
NAMED_INDEXES = ("events_first_seen", "events_active")
PLANS = (
    ("note_rows", "SELECT * FROM note_rows WHERE ref = 'x'"),
    ("note_rows", "SELECT * FROM note_rows WHERE target = 'x'"),
    ("actions", "SELECT * FROM actions WHERE ref = 'x'"),
    ("event_rows", "SELECT * FROM event_rows WHERE session = 's' AND turn = 1"),
    ("work", "SELECT * FROM work WHERE session = 's' AND turn = 1 AND project = 'p'"),
    ("test_runs", "SELECT * FROM test_runs WHERE changed_seq > 5"),
    ("event_rows", "SELECT * FROM event_rows WHERE seq > 5"),
    ("problems", "SELECT * FROM problems WHERE session = 's' AND seq > 1"),
)


class Migration(Case):
    legacy = True  # the store under construction is a schema-9 store

    def v9(self, _name="v9.db"):
        """A schema-9 store with a few sessions and a forgotten note, closed; returns its path."""
        self.talk("s1", "/work/alpha", "tabstop open: one", "tabstop decided: two")
        self.talk("s2", "/work/beta", "tabstop open: three")
        self.read()
        self.act(self.sql("SELECT ref FROM notes ORDER BY ref LIMIT 1")[0][0], "forget")
        self.sql(
            "INSERT INTO problems (session, event_ref, kind, detail, at) VALUES ('s1', '', "
            "'bad-line', 'legacy problem', '2026-11-01T10:05:00+00:00')"
        )
        self.sql(
            "INSERT INTO problems (session, event_ref, kind, detail, at) VALUES ('s2', 'e', "
            "'changed-text', 'legacy event problem', '2026-11-01T10:06:00+00:00')"
        )
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.old_columns = {
            t: self.sql(f"PRAGMA table_info({t})")
            for t in (
                "event_rows",
                "note_rows",
                "work",
                "actions",
                "sources",
                "problems",
                "delivered",
                "project_paths",
                "ignored",
                "read_scope",
            )
        }
        self.old_rows = {
            t: [
                tuple(r)
                for r in self.sql(
                    f"SELECT {','.join(c[1] for c in cols)} FROM {t} ORDER BY {order(len(cols))}"
                )
            ]
            for t, cols in self.old_columns.items()
        }
        self.before = {
            "notes": [
                tuple(r)
                for r in self.sql(
                    "SELECT session, event_ref, position, substr(ref, 1, 9), seq FROM note_rows "
                    "ORDER BY 1,2,3"
                )
            ],
            "problems": [tuple(r) for r in self.sql("SELECT id, seq FROM problems")],
            "events": self.sql("SELECT count(*) FROM event_rows")[0][0],
            "counts": {
                t: self.sql(f"SELECT count(*) FROM {t}")[0][0]
                for t in (
                    "event_rows",
                    "note_rows",
                    "work",
                    "actions",
                    "sources",
                    "problems",
                    "delivered",
                    "project_paths",
                )
            },
            "sources": [
                (r["path"], r["read_to"]) for r in self.sql("SELECT path, read_to FROM sources")
            ],
        }
        return self.db_path

    def migrated(self):
        path = self.v9()
        self.db.close()
        db = readlib.impl(False).store_connection.connect(path)
        self.addCleanup(db.close)
        return db

    @new
    def test_migration_9_to_10(self):
        db = self.migrated()
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
        self.assertEqual(
            db.execute("SELECT count(*) FROM event_rows").fetchone()[0],
            self.before["events"],
            "every row survives",
        )
        self.assertEqual(
            {r[0] for r in db.execute("SELECT cwd FROM folders")}, {"/work/alpha", "/work/beta"}
        )
        for table, columns in NEW_COLUMNS.items():
            have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            self.assertLessEqual(set(columns), have, table)
        self.assertEqual(
            {
                t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                for t in self.before["counts"]
            },
            self.before["counts"],
            "every row of every table survives",
        )
        self.assertEqual(
            {
                r["path"]: r["first_state"]
                for r in db.execute("SELECT path, first_state FROM sources")
            },
            {path: (0 if read_to > 0 else 2) for path, read_to in self.before["sources"]},
            "first_state is 0 for read_to > 0, 2 for read_to = 0",
        )
        self.assertEqual(
            {r[0] for r in db.execute("SELECT prov FROM problems")},
            {0},
            "legacy problems have prov = 0 (and there are some)",
        )
        self.assertEqual(
            {r[0] for r in db.execute("SELECT seq FROM event_rows")},
            {0},
            "new zero-valued columns stay 0",
        )
        self.assertEqual(
            [
                tuple(r)
                for r in db.execute(
                    "SELECT session, event_ref, position, substr(ref, 1, 9), seq FROM note_rows "
                    "ORDER BY 1,2,3"
                )
            ],
            self.before["notes"],
            "note seq byte-identical",
        )
        self.assertEqual(
            [tuple(r) for r in db.execute("SELECT id, seq FROM problems")], self.before["problems"]
        )
        triggers = [
            (r[0], r[1].lower())
            for r in db.execute("SELECT tbl_name, sql FROM sqlite_master WHERE type = 'trigger'")
        ]
        for table in ("event_rows", "work", "test_runs", "sources"):
            self.assertTrue(
                [t for t in triggers if t[0] == table and "folders" in t[1]],
                f"a folders trigger on {table}",
            )
        for table in (
            "event_rows",
            "work",
            "test_runs",
            "actions",
            # open question 3: ingest overhead made per-row insert triggers cost 1.3x+, so the
            # writers
            # stamp (test_single_writer.py)
        ):
            self.assertFalse(
                [
                    t
                    for t in triggers
                    if t[0] == table
                    and "after insert" in t[1]
                    and ("seq" in t[1] or "folders" in t[1])
                ],
                f"no per-row insert trigger on {table}",
            )
        self.assertTrue(
            [t for t in triggers if t[0] == "test_runs" and "changed_seq" in t[1]],
            "a changed_seq trigger",
        )
        self.assertTrue(
            [t for t in triggers if t[0] == "ignored" and "ignore_generation" in t[1]],
            "the ignore_generation bumper",
        )
        for table, column in (
            ("event_rows", "seq"),
            ("work", "seq"),
            ("test_runs", "seq"),
            ("test_runs", "changed_seq"),
            ("actions", "seq"),
        ):
            self.assertEqual(
                {r[0] for r in db.execute(f"SELECT {column} FROM {table}")} - {0},
                set(),
                f"{table}.{column} stays 0 for migrated rows",
            )
        for table in (
            "event_rows",
            "note_rows",
            "work",
            "actions",
            "sources",
            "problems",
            "delivered",
            "project_paths",
            "ignored",
            "read_scope",
        ):
            columns = [c[1] for c in self.old_columns[table]]
            if table in ("note_rows", "actions"):  # schema 16 widens a note ref; 9 characters stay
                columns = ["substr(ref, 1, 9)" if c == "ref" else c for c in columns]
            now = [
                tuple(r)
                for r in db.execute(
                    f"SELECT {','.join(columns)} FROM {table} ORDER BY {order(len(columns))}"
                )
            ]
            self.assertEqual(
                now,
                self.old_rows[table],
                f"{table}: every surviving row is byte-identical in the schema-9 columns",
            )
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        self.assertLessEqual(set(NAMED_INDEXES), names)
        for _, query in PLANS:
            plan = " ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + query))
            self.assertIn("USING", plan, query)
        keys = db.execute("SELECT at, at_key FROM event_rows").fetchall()

        def micros(at):
            return (
                datetime.fromisoformat(at.replace("Z", "+00:00"))
                - datetime(1970, 1, 1, tzinfo=timezone.utc)
            ) // timedelta(microseconds=1)  # independent of any time_key

        self.assertTrue(
            keys and all(r[1] == micros(r[0]) for r in keys),
            "at_key equals the epoch microseconds of at (self.E is the legacy package here, which "
            "has no time_key)",
        )

    @new
    def test_migration_rolls_back_on_failure(self):
        path = self.v9()
        self.db.close()
        raw = sqlite3.connect(path)
        raw.execute(
            "CREATE VIEW problem_folders AS SELECT 1 AS problem"
        )  # makes CREATE TABLE problem_folders fail
        raw.commit()
        raw.close()
        with self.assertRaises(sqlite3.OperationalError):
            readlib.impl(False).store_connection.connect(path).close()
        raw = sqlite3.connect(path)
        self.addCleanup(raw.close)
        self.assertEqual(
            raw.execute("PRAGMA user_version").fetchone()[0], 9, "the version did not move"
        )
        self.assertNotIn(
            "first_state",
            {r[1] for r in raw.execute("PRAGMA table_info(sources)")},
            "no half-migrated column",
        )

    @new
    def test_fresh_and_older_schemas_reach_10(self):
        fresh = readlib.impl(False).store_connection.connect(self.dir / "fresh.db")
        self.addCleanup(fresh.close)
        self.assertEqual(fresh.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
        self.assertIn("folders", {r[0] for r in fresh.execute("SELECT name FROM sqlite_master")})
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "schema8_db", Path(__file__).resolve().parent / "schema8_db.py"
        )
        schema8 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(schema8)
        old = self.dir / "v8.db"
        schema8.connect(old).close()  # the real frozen schema-8 opener makes a schema-8 store
        db = readlib.impl(False).store_connection.connect(old)
        self.addCleanup(db.close)
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA, "8 -> current"
        )

    @new
    def test_the_schema_9_opener_refuses_10(self):
        fresh = readlib.impl(False).store_connection.connect(self.dir / "fresh.db")
        fresh.close()
        with self.assertRaises(readlib.impl(True).store_errors.SchemaMismatch):
            readlib.impl(True).store_connection.connect(self.dir / "fresh.db")

    @new
    def test_upgrade_is_idempotent(self):
        db = self.migrated()
        before = [tuple(r) for r in db.execute("SELECT name, sql FROM sqlite_master ORDER BY name")]
        db.execute("BEGIN")
        readlib.impl(False).store_migrations.upgrade_10(db)
        db.execute("COMMIT")
        self.assertEqual(
            before,
            [tuple(r) for r in db.execute("SELECT name, sql FROM sqlite_master ORDER BY name")],
        )

    @new
    def test_dispatcher_runs_upgrade_10(self):
        self.migrated()
        with mock.patch(
            "tabstop.store.migrations.upgrade_10",
            wraps=readlib.impl(False).store_migrations.upgrade_10,
        ) as spy:
            path = self.dir / "v9b.db"
            readlib.impl(True).store_connection.connect(path).close()
            readlib.impl(False).store_connection.connect(path).close()
        self.assertEqual(spy.call_count, 1)

    @new
    def test_two_simultaneous_openers_migrate_once(self):
        path = self.v9()
        self.db.close()
        code = (
            "import sys; sys.path.insert(0, {!r}); "
            "import tabstop.store.connection as d; d.connect({!r}).close()"
        ).format(str(ROOT / "src"), str(path))
        procs = [
            subprocess.Popen([sys.executable, "-c", code], stderr=subprocess.PIPE) for _ in range(2)
        ]
        for proc in procs:
            _, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err.decode())
        raw = sqlite3.connect(path)
        self.addCleanup(raw.close)
        self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
        self.assertEqual(raw.execute("SELECT count(*) FROM folders").fetchone()[0], 2)


class Stamps(Case):
    legacy = False

    def written(self, session, ref, cwd, text="x"):
        """One event through the product writer (store_event), which stamps seq and the folder
        itself."""
        from types import SimpleNamespace

        event = SimpleNamespace(
            ref=ref,
            cwd=cwd,
            root=cwd,
            turn=1,
            at="2026-11-01T10:00:00+00:00",
            who="ai",
            how="reply",
            text=text,
            byte=0,
            inherited=False,
        )
        self.assertTrue(self.E.store_ingest.store_event(self.db, session, event, set(), []))

    @new
    def test_trigger_sequence_rolls_back_with_transaction(self):
        before = self.E.store_meta.meta_value(self.db, "seq")
        self.db.execute("BEGIN")
        self.written("s", "e1", "/work/alpha")  # the writer takes the number inside the transaction
        inside = self.sql("SELECT seq FROM event_rows")[0][0]
        self.db.execute("ROLLBACK")
        self.assertGreater(inside, 0, "the trigger stamped an allocator value")
        self.assertEqual(
            self.E.store_meta.meta_value(self.db, "seq"),
            before,
            "the allocator rolled back with the transaction",
        )

    @new
    def test_allocator_values_never_reused(self):
        self.written("s", "e1", "/work/alpha")
        self.written("s", "e2", "/work/alpha", "y")
        high = max(r[0] for r in self.sql("SELECT seq FROM event_rows"))
        self.sql("DELETE FROM event_rows WHERE seq = ?", high)
        self.written("s", "e3", "/work/alpha", "z")
        self.assertGreater(self.sql("SELECT seq FROM event_rows WHERE ref = 'e3'")[0][0], high)

    @new
    @unittest.skipUnless(
        os.environ.get("READPATH_NIGHTLY"),
        "is a timing measurement: nightly gate (READPATH_NIGHTLY=1)",
    )
    def test_trigger_overhead_bounded(self):
        """ingest of 20,000 events through the reader path (parse, store, notes, triggers), legacy
        package against new, one synthetic
        transcript, alternating runs, median of 5. Not raw INSERTs: the bound is on ingest."""
        import shutil
        import statistics
        import time

        from fake import START, FakeSession

        clock_module = clock
        seed = self.dir / "seed-root"
        seed.mkdir()
        fake = FakeSession(seed, "m6", cwd="/work/m6", folder="-work-m6", at=START)
        for i in range(10000):
            fake.typed(f"step {i}")
            fake.ai(f"done {i}\ntabstop open: item {i}" if i % 50 == 0 else f"done {i}")

        def ingest(legacy, n):
            E = readlib.impl(legacy)
            root = self.dir / f"root-{legacy}-{n}"
            shutil.copytree(seed, root)
            with mock.patch.object(
                sqlite3, "connect", clock_module.real_connect
            ):  # timing runs without the fixture stamping of tests/clock.py
                db = E.store_connection.connect(self.dir / f"m6-{legacy}-{n}.db")
                began = time.perf_counter()
                E.store_reader.read_all(db, root, NOW)
                took = time.perf_counter() - began
            events = db.execute("SELECT count(*) FROM event_rows").fetchone()[0]
            db.close()
            return took, events

        old, new_ = [], []
        for n in range(5):
            for legacy, bucket in (
                ((True, old), (False, new_)) if n % 2 == 0 else ((False, new_), (True, old))
            ):
                took, events = ingest(legacy, n)
                self.assertGreaterEqual(events, 20000, "the transcript was read in full")
                bucket.append(took)
        ratio = statistics.median(new_) / statistics.median(old)
        print(
            f"ingest ratio {ratio:.2f} (legacy median {statistics.median(old):.2f}s, new "
            f"{statistics.median(new_):.2f}s, load {os.getloadavg()[0]:.1f})",
            file=sys.stderr,
        )
        self.assertLessEqual(ratio, 1.3)

    @new
    def test_rebuild_interruption_recovery(self):
        self.talk("s1", "/work/alpha", "tabstop open: a", "tabstop open: b", "tabstop open: c")
        self.read()
        calls = []
        real = self.E.store_ingest.store_event

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 3:
                raise sqlite3.OperationalError("interrupted")
            return real(*args, **kwargs)

        # whether the rebuild surfaces or absorbs the interruption, it must have happened
        with (
            mock.patch("tabstop.store.batch.store_event", flaky),
            contextlib.suppress(Exception),
        ):
            self.E.store_reader.rebuild(self.db, self.root, force=True)
        self.assertGreaterEqual(
            len(calls), 3, "the injected interruption happened inside the rebuild"
        )
        self.E.store_reader.rebuild(self.db, self.root, force=True)
        seqs = [r[0] for r in self.sql("SELECT seq FROM event_rows")]
        self.assertTrue(
            seqs and len(set(seqs)) == len(seqs) and 0 not in seqs,
            "event seq values are unique and stamped after recovery",
        )
        self.assertIn("/work/alpha", {r[0] for r in self.sql("SELECT cwd FROM folders")})

    @new
    def test_reader_hook_cli_concurrent_wal(
        self,
    ):  # the background reader, the prompt hook and the CLI at once over WAL
        s = self.session("m11", "/work/alpha")
        s.typed("start")
        s.ai("tabstop open: first")
        self.read()
        env = {
            **os.environ,
            "TABSTOP_DB": str(self.db_path),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
            "HOME": str(self.dir),
            "NO_COLOR": "1",
        }
        data = json.dumps(
            {"cwd": "/work/alpha", "session_id": "m11", "transcript_path": str(s.path)}
        )
        feed = self.dir / "hook-input.json"
        feed.write_text(data)
        errors, procs = [], []
        stop = threading.Event()

        def reader():
            try:
                conn = self.E.store_connection.connect(self.db_path)
                for i in range(15):
                    s.typed(f"more {i}")
                    s.ai(f"tabstop open: item {i}")
                    self.E.store_reader.read_all(conn, self.root, NOW)
                conn.close()
            except Exception as error:
                errors.append(repr(error))
            finally:
                stop.set()

        thread = threading.Thread(target=reader)
        snapshot = self.E.store_connection.connect(self.db_path)
        snapshot.execute("BEGIN")
        before = snapshot.execute("SELECT count(*) FROM event_rows").fetchone()[0]
        thread.start()
        while not stop.is_set() or len(procs) < 6:
            argv = (
                ["prompt"] if len(procs) % 2 == 0 else []
            )  # [] is the overview: it runs from any folder
            procs.append(
                subprocess.Popen(
                    [sys.executable, str(ROOT / "tabstop.py"), *argv],
                    stdin=open(feed, "rb"),  # noqa: SIM115
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    cwd=str(self.dir),
                )
            )
            if len(procs) > 40:
                break
        thread.join(60)
        self.assertFalse(thread.is_alive(), "the reader finished")
        for proc in procs:
            _out, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err.decode()[-200:])
            self.assertNotIn(b"locked", err.lower())
        self.assertEqual(errors, [])
        self.assertEqual(
            snapshot.execute("SELECT count(*) FROM event_rows").fetchone()[0],
            before,
            "a reader's snapshot is stable under WAL",
        )
        snapshot.execute("COMMIT")
        snapshot.close()
        seqs = [r[0] for r in self.sql("SELECT seq FROM event_rows")]
        self.assertTrue(
            seqs and all(seqs) and len(set(seqs)) == len(seqs),
            "the reader's rows got unique allocator values from the triggers",
        )

    @new
    def test_preview_allocator_rolls_back(self):
        self.talk("s1", "/work/alpha", "tabstop open: keep me")
        self.read()
        ref = self.sql("SELECT ref FROM note_rows")[0][0]
        before = self.E.store_meta.meta_value(self.db, "seq")
        self.db.execute("SAVEPOINT p")
        self.E.store_actions.record_action(self.db, ref, "forget", NOW)
        taken = self.sql("SELECT seq FROM actions")[0][0]
        self.db.execute("ROLLBACK TO p")
        self.db.execute("RELEASE p")
        self.assertGreater(taken, before, "the action took an allocator value inside the savepoint")
        self.assertEqual(
            self.E.store_meta.meta_value(self.db, "seq"),
            before,
            "and it was rolled back with the savepoint",
        )

    @preserves
    def test_savepoint_preview_leaves_no_trace(self):
        self.talk("s1", "/work/alpha", "tabstop decided: keep me")
        self.read()
        ref = self.sql("SELECT ref FROM note_rows")[0][0]
        before = self.snapshot_digest()
        shown = self.E.view.preview(self.db, ref, "forget", NOW)
        self.assertEqual([(s.ref, status) for s, status in shown], [(ref, "forgotten")])
        self.assertEqual(self.snapshot_digest(), before)
        self.assertFalse(self.db.in_transaction)


if __name__ == "__main__":
    unittest.main()

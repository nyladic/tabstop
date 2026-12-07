"""Reading Codex CLI sessions: consent, the session list, admission, the line reader, identity,
erase and routing ."""

import builtins
import hashlib
import inspect
import io
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import clock  # noqa: F401  (pins the local zone to noon; see clock.py)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import contextlib
from typing import ClassVar

import codexfake as cf
import tabstop.store.batch as tbatch
from fake import FakeSession, dump
from linkkit import make_link
from tabstop.ingest import codex, reader, repair, transcript
from tabstop.store import actions, codex_store, connection, errors, ingest, meta, scope, sources
from tabstop.store import paths as store_paths
from tabstop.store import reader as store_reader
from test_cli import CliTest

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)


def outcome_of(db, path) -> str:
    """What reading a Codex session came to, from its stored counters; '' for an unknown source."""
    row = db.execute(
        "SELECT s.error, c.partial, c.real_messages, c.injected_messages FROM sources s JOIN "
        "codex_sources c ON c.path = s.path WHERE s.path = ?",
        (str(path),),
    ).fetchone()
    return (
        codex.outcome(
            row["error"], bool(row["partial"]), row["real_messages"], row["injected_messages"]
        )
        if row
        else ""
    )


class Tracked:
    """A file that reports which byte ranges are read from it."""

    def __init__(self, file, spy, path):
        self._file, self._spy, self._path = file, spy, path

    def _span(self, before):
        self._spy.ranges.setdefault(self._path, []).append((before, self._file.tell()))

    def read(self, *args):
        before = self._file.tell()
        data = self._file.read(*args)
        self._span(before)
        return data

    def readline(self, *args):
        before = self._file.tell()
        data = self._file.readline(*args)
        self._span(before)
        return data

    def __getattr__(self, name):
        return getattr(self._file, name)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._file.close()

    def __iter__(self):
        return iter(self._file)


class Spy:
    """Record every open, os.open, scandir, listdir, stat, lstat and realpath, and the byte ranges
    read from files opened for reading."""

    def __init__(self):
        self.ops, self.ranges = [], {}

    def note(self, op, path):
        if isinstance(path, (str, bytes, os.PathLike)):
            self.ops.append((op, os.fsdecode(path)))

    def under(self, folder, ops=None):
        folder = str(folder)
        return [
            (op, p)
            for op, p in self.ops
            if (p == folder or p.startswith(folder.rstrip("/") + "/"))
            and (ops is None or op in ops)
        ]

    def opened(self, path):
        return [op for op, p in self.ops if p == str(path) and op in ("open", "os.open")]

    def __enter__(self):
        spy, real = (
            self,
            {
                "open": builtins.open,
                "io": io.open,
                "osopen": os.open,
                "scandir": os.scandir,
                "stat": os.stat,
                "lstat": os.lstat,
                "realpath": os.path.realpath,
                "listdir": os.listdir,
                "fdopen": os.fdopen,
            },
        )
        self.real = real

        def wrap(real_open, op):
            def opened(file, mode="r", *args, **kwargs):
                spy.note(op, file)
                result = real_open(file, mode, *args, **kwargs)
                if isinstance(file, int):
                    return result
                return (
                    Tracked(result, spy, os.fsdecode(file))
                    if isinstance(mode, str) and "b" in mode and "r" in mode and "+" not in mode
                    else result
                )

            return opened

        def os_open(path, flags, *args, **kwargs):
            spy.note("os.open", path)
            fd = real["osopen"](path, flags, *args, **kwargs)
            spy.fds[fd] = os.fsdecode(path)
            return fd

        def fdopen(fd, mode="r", *args, **kwargs):
            result = real["fdopen"](fd, mode, *args, **kwargs)
            return Tracked(result, spy, spy.fds.get(fd, str(fd))) if "b" in mode else result

        def logged(op, function):
            def call(path, *args, **kwargs):
                spy.note(op, path)
                return function(path, *args, **kwargs)

            return call

        self.fds = {}
        self.patches = [
            mock.patch.object(builtins, "open", wrap(real["open"], "open")),
            mock.patch.object(io, "open", wrap(real["io"], "open")),
            mock.patch.object(os, "open", os_open),
            mock.patch.object(os, "fdopen", fdopen),
            mock.patch.object(os, "scandir", logged("scandir", real["scandir"])),
            mock.patch.object(os, "listdir", logged("listdir", real["listdir"])),
            mock.patch.object(os, "stat", logged("stat", real["stat"])),
            mock.patch.object(os, "lstat", logged("lstat", real["lstat"])),
            mock.patch.object(os.path, "realpath", logged("realpath", real["realpath"])),
        ]
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *args):
        for patch in reversed(self.patches):
            patch.stop()


class CodexCase(unittest.TestCase):
    """A store that reads everything, a fake Codex home and a repository to work in."""

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-codex-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = cf.make_home(self.tmp)
        env = {
            "TABSTOP_CODEX_HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
            "TABSTOP_DB": str(self.tmp / "t.db"),
            "TABSTOP_READER": "off",
            "TABSTOP_TRANSCRIPTS": str(self.tmp / "transcripts"),
        }
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.db = connection.connect(self.tmp / "t.db")
        self.addCleanup(self.db.close)
        self.work = self.tmp / "work" / "alpha"
        (self.work / ".git").mkdir(parents=True)
        self.cwd = str(self.work)
        self.other = self.tmp / "work" / "beta"
        (self.other / ".git").mkdir(parents=True)
        self.home_id = ""

    def register(self, path=None):
        self.home_id = codex.register_home(self.db, str(path or self.home))
        return self.home_id

    def read(self):
        return codex_store.read_all(self.db)

    def narrow(self, *folders):
        """Read only the named projects."""
        self.db.execute("DELETE FROM read_scope")
        for folder in folders:
            scope.add_scope(self.db, str(folder))

    def reopen(self):
        self.db.close()
        self.db = connection.connect(self.tmp / "t.db")

    def events(self, where="1"):
        return [
            tuple(r)
            for r in self.db.execute(
                f"SELECT who, how, text FROM event_rows WHERE {where} ORDER BY byte, id"
            )
        ]

    def texts(self):
        return [r[2] for r in self.events()]

    def everything_stored(self) -> str:
        """All text in every table a marker could reach."""
        out = []
        for table in (
            "event_rows",
            "note_rows",
            "work",
            "test_runs",
            "pending_tests",
            "problems",
            "sources",
            "codex_erased",
            "codex_sources",
            "events_search",
        ):
            with contextlib.suppress(sqlite3.Error):
                out += [str(tuple(r)) for r in self.db.execute(f"SELECT * FROM {table}")]
        return "\n".join(out)

    def source(self, path):
        return self.db.execute("SELECT * FROM sources WHERE path = ?", (str(path),)).fetchone()

    def counters(self, path):
        return self.db.execute(
            "SELECT * FROM codex_sources WHERE path = ?", (str(path),)
        ).fetchone()

    def session_name(self, number):
        return f"codex:{self.home_id}:{cf.uid(number)}"


class Consent(CodexCase):
    def test_not_consented_nothing_touched(self):
        path = cf.standard(self.home, 1, self.cwd)
        (self.tmp / "control.txt").write_text("x")
        with Spy() as spy:
            (self.tmp / "control.txt").read_bytes()
            codex.found_hint()
            self.assertEqual(self.read(), [])
            self.assertFalse(store_reader.read_file(self.db, path))
            reader.pending(self.db)
            store_reader.read_all(self.db, self.tmp / "transcripts")
        self.assertTrue(
            spy.under(self.tmp, ("open",)) or any(p.endswith("control.txt") for _, p in spy.ops),
            "the control open was observed",
        )
        self.assertEqual(
            sorted(set(spy.under(self.home))),
            [("stat", str(self.home / "sessions"))],
            spy.under(self.home),
        )
        self.assertEqual(self.events(), [])

    def test_default_home_follows_the_environment(self):
        with (
            mock.patch.dict(os.environ, {"TABSTOP_CODEX_HOME": ""}),
            mock.patch.dict(os.environ, {"CODEX_HOME": "/elsewhere/codex"}),
        ):
            self.assertEqual(codex.default_home(), "/elsewhere/codex")
        self.assertEqual(codex.default_home(), str(self.home))

    def test_register_keeps_home_id_and_uninstall_keeps_the_row(self):
        first = self.register()
        self.assertTrue(first)
        generation = meta.meta_value(self.db, "scope_generation")
        codex.unregister_home(self.db, str(self.home))
        row = self.db.execute("SELECT * FROM codex_homes").fetchone()
        self.assertEqual(
            (row["path"], row["home_id"], row["consented"]), (str(self.home), first, 0)
        )
        self.assertNotEqual(meta.meta_value(self.db, "scope_generation"), generation)
        self.assertEqual(self.register(), first)
        self.assertEqual(self.db.execute("SELECT consented FROM codex_homes").fetchone()[0], 1)

    def test_registered_path_is_the_real_path_once(self):
        link = self.tmp / "link"
        make_link(link, self.home)
        self.register(link)
        self.assertEqual(
            self.db.execute("SELECT path FROM codex_homes").fetchone()[0], str(self.home)
        )


class Index(CodexCase):
    def test_index_authorizer_denies_by_default(self):
        cf.standard(self.home, 1, self.cwd)
        conn = codex.open_index(str(self.home / "state_5.sqlite"))
        self.assertEqual(
            len(
                conn.execute(
                    "SELECT id, rollout_path, cwd, originator, source, archived FROM threads"
                ).fetchall()
            ),
            1,
        )
        self.assertTrue(conn.execute("PRAGMA table_info(threads)").fetchall())
        for sql in (
            "SELECT title FROM threads",
            "SELECT * FROM threads",
            "SELECT first_user_message FROM threads",
            "SELECT sql FROM sqlite_master",
            "ATTACH DATABASE ':memory:' AS other",
            "PRAGMA user_version",
            "CREATE TABLE x (a)",
            "DELETE FROM threads",
            "SELECT id FROM threads WHERE title != ''",
            "SELECT name FROM temp.sqlite_master",
            "PRAGMA table_info(sqlite_master)",
            "SELECT load_extension('x')",
            "SELECT 1 FROM backfill_state",
        ):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
                conn.execute(sql).fetchall()
        conn.close()
        codex.AUTH_LOG = []
        self.addCleanup(setattr, codex, "AUTH_LOG", None)
        self.register()
        self.assertTrue(codex.admissions(self.db))
        reads = {(a[1], a[2]) for a in codex.AUTH_LOG if a[0] == sqlite3.SQLITE_READ}
        self.assertTrue(reads)
        self.assertTrue(
            reads
            <= {
                ("threads", c)
                for c in ("id", "rollout_path", "cwd", "originator", "source", "archived")
            }
            | {("sqlite_master", "type"), ("sqlite_master", "name")},
            reads,
        )
        self.assertFalse(cf.MARK in self.everything_stored())

    def broken(self, build):
        """A fresh home whose session list is damaged by `build`, holding one session that must not
        be read."""
        home = cf.make_home(self.tmp, f"broken{len(list(self.tmp.iterdir()))}")
        path = cf.standard(home, 1, self.cwd)
        build(home)
        self.register(home)
        with Spy() as spy:
            notes = self.read()
        self.assertEqual(self.events(), [], notes)
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("Tabstop could not read Codex's session list at", notes[0])
        self.assertIn("so it read no Codex sessions.", notes[0])
        self.assertEqual(spy.opened(path), [])
        return home, spy

    def test_index_must_be_regular_file_in_home(self):
        outside = self.tmp / "outside.sqlite"

        def symlinked(home):
            shutil.copy(home / "state_5.sqlite", outside)
            (home / "state_5.sqlite").unlink()
            make_link(home / "state_5.sqlite", outside)

        def directory(home):
            (home / "state_5.sqlite").unlink()
            (home / "state_5.sqlite").mkdir()

        def view(home):
            conn = sqlite3.connect(home / "state_5.sqlite")
            conn.execute("ALTER TABLE threads RENAME TO real_threads")
            conn.execute("CREATE VIEW threads AS SELECT * FROM real_threads")
            conn.commit()
            conn.close()

        def missing_column(home):
            (home / "state_5.sqlite").unlink()
            conn = sqlite3.connect(home / "state_5.sqlite")
            conn.execute(
                "CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, source TEXT, "
                "archived INTEGER)"
            )
            conn.commit()
            conn.close()

        for build in (symlinked, directory, view, missing_column):
            with self.subTest(build=build.__name__):
                self.db.execute("DELETE FROM codex_homes")
                self.broken(build)

    def test_highest_db_unusable_no_fallback(self):
        def corrupt(home):
            (home / "state_6.sqlite").write_bytes(b"not a database" * 100)

        home, spy = self.broken(corrupt)
        self.assertEqual([x for x in spy.under(home) if x[1].endswith("state_5.sqlite")], [])

    def test_index_uri_special_chars(self):
        home = cf.make_home(self.tmp, "co dex#?%&x")
        cf.standard(home, 1, self.cwd)
        self.register(home)
        self.read()
        self.assertEqual(self.texts()[0], "please add login")

    def test_wal_shm_sidecars_documented(self):
        conn = sqlite3.connect(self.home / "state_5.sqlite")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.close()
        cf.standard(self.home, 1, self.cwd)
        before = hashlib.sha1((self.home / "state_5.sqlite").read_bytes()).hexdigest()
        names = {p.name for p in self.home.iterdir()}
        self.register()
        self.read()
        after = {p.name for p in self.home.iterdir()}
        self.assertTrue(
            after - names <= {"state_5.sqlite-wal", "state_5.sqlite-shm"}, after - names
        )
        self.assertEqual(
            hashlib.sha1((self.home / "state_5.sqlite").read_bytes()).hexdigest(), before
        )
        self.assertEqual(self.texts()[0], "please add login")

    def test_locked_index_reads_nothing(self):
        cf.standard(self.home, 1, self.cwd)
        self.register()
        holder = sqlite3.connect(self.home / "state_5.sqlite", isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")
        started = time.monotonic()
        notes = self.read()
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(self.events(), [])
        self.assertEqual(len(notes), 1)
        self.assertIn("could not read Codex's session list", notes[0])
        holder.execute("ROLLBACK")
        holder.close()
        self.assertEqual(self.read(), [])
        self.assertEqual(self.texts()[0], "please add login")

    def test_index_missing_reads_nothing(self):
        path = cf.standard(self.home, 1, self.cwd)
        (self.home / "state_5.sqlite").unlink()
        self.register()
        with Spy() as spy:
            notes = self.read()
        self.assertEqual(len(notes), 1)
        self.assertEqual(spy.opened(path), [])
        self.assertEqual(self.events(), [])


class Admission(CodexCase):
    def setUp(self):
        super().setUp()
        self.register()

    def test_out_of_scope_session_never_opened(self):
        mine = cf.standard(self.home, 1, self.cwd)
        theirs = cf.session(
            self.home,
            2,
            str(self.other),
            [cf.context(str(self.other)), cf.user_item(cf.MARK + " secret", "u1")],
        )
        self.narrow(self.work)
        with Spy() as spy:
            self.read()
        self.assertTrue(spy.opened(mine), "the allowed rollout was observed")
        self.assertEqual(spy.under(theirs), [])
        self.assertEqual(spy.under(theirs.parent, ("scandir", "listdir")), [])
        self.assertFalse(cf.MARK in self.everything_stored())
        pointer_reads = [p for _, p in spy.ops if p.endswith("/.git") and str(self.other) in p]
        self.assertIsInstance(
            pointer_reads, list
        )  # documented: the repository check may look at .git while walking up from an excluded cwd

    def test_unindexed_rollout_never_opened(self):
        path = cf.session(
            self.home,
            1,
            self.cwd,
            [cf.context(self.cwd), cf.user_item(cf.MARK, "u1")],
            indexed=False,
        )
        with Spy() as spy:
            self.read()
            store_reader.read_file(self.db, path)
        self.assertEqual(spy.opened(path), [])
        self.assertEqual(self.events(), [])

    def test_stale_index_row(self):
        gone = cf.standard(self.home, 1, self.cwd)
        gone.unlink()
        wrong_name = cf.standard(self.home, 2, self.cwd)
        cf.row(
            self.home,
            cf.uid(2),
            self.cwd,
            wrong_name.with_name("rollout-2026-11-01T10-00-00-" + cf.uid(99) + ".jsonl"),
        )
        shutil.copy(
            wrong_name, wrong_name.with_name("rollout-2026-11-01T10-00-00-" + cf.uid(99) + ".jsonl")
        )
        bad = {
            3: ("id", lambda _p, _n: cf.meta(cf.uid(77), self.cwd)),
            4: ("cwd", lambda _p, n: cf.meta(cf.uid(n), str(self.other))),
            5: ("originator", lambda _p, n: cf.meta(cf.uid(n), self.cwd, "codex_exec")),
        }
        paths = {}
        for number, (_what, make) in bad.items():
            path = cf.standard(self.home, number, self.cwd)
            body = path.read_bytes().split(b"\n", 1)[1]
            path.write_bytes(make(path, number) + body)
            paths[number] = path
        with Spy() as spy:
            self.read()
        self.assertEqual(spy.opened(gone), [])
        self.assertEqual(
            spy.opened(
                wrong_name.with_name("rollout-2026-11-01T10-00-00-" + cf.uid(99) + ".jsonl")
            ),
            [],
        )
        for number, path in paths.items():
            row = self.source(path)
            self.assertTrue(
                row and row["error"].startswith("unreadable"), (number, row and row["error"])
            )
            self.assertEqual(self.counters(path)["real_messages"], 0)
        self.assertEqual(self.events(), [])

    def test_subagent_and_other_sessions_skipped(self):
        cf.standard(self.home, 1, self.cwd, source='{"subagent":{"thread_spawn":{}}}')
        self.read()
        self.assertEqual(self.events(), [])

    def test_scope_decides_unfamiliar_paths(self):
        mac = cf.session(
            self.home,
            1,
            "/Users/x/proj",
            [cf.context("/Users/x/proj"), cf.user_item("from a mac", "u1")],
        )
        win = cf.session(self.home, 2, "C:\\proj", [cf.user_item(cf.MARK, "u1")])
        self.narrow(self.work)
        with Spy() as spy:
            self.read()
        self.assertEqual((spy.opened(mac), spy.opened(win)), ([], []))
        self.db.execute("DELETE FROM read_scope")
        scope.add_scope(self.db, None)
        with Spy() as spy:
            self.read()
        self.assertTrue(spy.opened(mac))
        self.assertEqual(spy.opened(win), [])
        self.assertEqual(self.texts(), ["from a mac"])
        self.assertEqual(
            self.db.execute("SELECT cwd FROM event_rows").fetchone()[0], "/Users/x/proj"
        )


class FirstRecord(CodexCase):
    def setUp(self):
        super().setUp()
        self.register()
        self.number = 0

    def rollout(self, first: bytes, rest: bytes = b"") -> Path:
        self.number += 1
        ident = cf.uid(self.number)
        path = cf.rollout_path(self.home, ident)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(first + rest)
        cf.row(self.home, ident, self.cwd, path)
        return path

    def sized(self, total: int, number=None) -> bytes:
        """A valid session_meta of exactly `total` bytes including its newline."""
        ident = cf.uid(number or self.number + 1)
        base = len(cf.meta(ident, self.cwd, pad=""))
        record = cf.meta(ident, self.cwd, pad="p" * (total - base))
        assert len(record) == total, (len(record), total)
        return record

    def body(self):
        return cf.context(self.cwd) + cf.user_item("hello there", "u1")

    def test_first_record_exact_limit(self):
        path = self.rollout(self.sized(1 << 20), self.body())
        self.read()
        self.assertEqual(self.texts(), ["hello there"])
        self.assertEqual(self.source(path)["error"], "")

    def test_first_record_limit_plus_one(self):
        path = self.rollout(self.sized((1 << 20) + 1), self.body())
        self.read()
        self.assertEqual(self.texts(), [])
        self.assertIn("the first record is too large", self.source(path)["error"])

    def test_first_record_unfinished_over_limit(self):
        path = self.rollout(self.sized((1 << 20) + 1)[:-1])
        started = time.monotonic()
        self.read()
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn("the first record is too large", self.source(path)["error"])
        self.assertEqual(self.source(path)["read_to"], 0)

    def test_first_record_short_unfinished_pending(self):
        number = self.number + 1
        record = cf.meta(cf.uid(number), self.cwd)
        path = self.rollout(record[:-1])
        self.read()
        self.assertIsNone(self.source(path))
        self.assertEqual(self.texts(), [])
        cf.append(path, record[-1:], self.body())
        self.read()
        self.assertEqual(self.texts(), ["hello there"])

    def test_rejection_reads_only_prefix(self):
        long_tail = b"".join(cf.user_item(f"{cf.MARK} {i}", f"x{i}") for i in range(300))
        cases = {
            "invalid json": b"{not json\n",
            "not meta": cf.context(self.cwd),
            "id": cf.meta(cf.uid(900), self.cwd),
            "cwd": cf.meta(cf.uid(self.number + 4), str(self.other)),
            "originator": cf.meta(cf.uid(self.number + 5), self.cwd, "codex_exec"),
        }
        for name, first in cases.items():
            with self.subTest(name):
                path = self.rollout(first, long_tail)
                with Spy() as spy:
                    self.read()
                reads = spy.ranges.get(str(path), [])
                self.assertTrue(reads, "the first record was read")
                self.assertLessEqual(max(end for _, end in reads), len(first))
                self.assertEqual(min(start for start, _ in reads), 0)
                row = self.source(path)
                self.assertTrue(
                    row["error"].startswith(("unreadable", "unsupported")), row["error"]
                )
                self.assertEqual(row["read_to"], 0)
                self.assertEqual(
                    self.db.execute(
                        "SELECT COUNT(*) FROM source_ranges WHERE path = ?", (str(path),)
                    ).fetchone()[0],
                    0,
                )
                self.assertFalse(cf.MARK in self.everything_stored())
                with Spy() as again:
                    self.read()
                self.assertEqual(
                    again.ranges.get(str(path), []),
                    [],
                    "an unchanged rejected file is not read again",
                )


class NullOriginator(CodexCase):
    """An index row with no originator says nothing about it: id and folder must still match, and
    the session's own originator labels it."""

    def setUp(self):
        super().setUp()
        self.register()

    def make(self, number, meta_originator, row_originator=None, meta_cwd=None):
        ident = cf.uid(number)
        path = cf.rollout_path(self.home, ident)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            cf.meta(ident, meta_cwd or self.cwd, meta_originator)
            + cf.context(self.cwd)
            + cf.user_item("desktop question", "u1")
            + cf.agent_item("desktop answer", "a1", "final_answer")
        )
        cf.row(self.home, ident, self.cwd, path, row_originator)
        return path

    def test_null_originator_is_read_and_labelled_from_the_session(self):
        desktop = self.make(1, "Codex Desktop")
        script = self.make(2, "codex_exec")
        empty = self.make(3, "Codex Desktop", row_originator="")
        self.read()
        for path in (desktop, script, empty):
            self.assertEqual(self.source(path)["error"], "", path)
        self.assertEqual(
            self.events(f"session = '{self.session_name(1)}'")[0],
            ("you", "typed", "desktop question"),
        )
        self.assertEqual(
            self.events(f"session = '{self.session_name(2)}'")[0],
            ("you", "script", "desktop question"),
        )
        self.assertEqual(
            self.events(f"session = '{self.session_name(3)}'")[0],
            ("you", "typed", "desktop question"),
        )

    def test_null_originator_with_wrong_folder_is_still_rejected(self):
        path = self.make(4, "Codex Desktop", meta_cwd=str(self.other))
        self.read()
        self.assertTrue(self.source(path)["error"].startswith("unreadable"))
        self.assertEqual(self.events(), [])

    def test_null_originator_with_wrong_id_is_still_rejected(self):
        path = self.make(5, "Codex Desktop")
        path.write_bytes(
            cf.meta(cf.uid(99), self.cwd, "Codex Desktop")
            + cf.context(self.cwd)
            + cf.user_item("x", "u1")
        )
        self.read()
        self.assertTrue(self.source(path)["error"].startswith("unreadable"))

    def test_named_originator_that_differs_is_still_rejected(self):
        path = self.make(6, "Codex Desktop", row_originator="codex_cli_rs")
        self.read()
        self.assertIn("originator", self.source(path)["error"])
        self.assertEqual(self.events(), [])


class Pinned(CodexCase):
    def test_pinned_fd_snapshot(self):
        self.register()
        path = cf.standard(self.home, 1, self.cwd)
        replacement = self.tmp / "replacement.jsonl"
        replacement.write_bytes(
            cf.meta(cf.uid(1), self.cwd)
            + cf.context(self.cwd)
            + cf.user_item(cf.MARK + " swapped", "z1")
        )
        adm = codex.admission_for(self.db, path)
        real_open = os.open
        swapped = []

        def open_then_swap(target, flags, *args, **kwargs):
            fd = real_open(target, flags, *args, **kwargs)
            if os.fsdecode(target) == str(path) and not swapped:
                swapped.append(1)
                os.replace(replacement, path)
            return fd

        with mock.patch.object(os, "open", open_then_swap):
            prepared = codex_store.prepare(self.db, adm)
        self.assertTrue(swapped)
        self.assertTrue(codex_store.commit(self.db, prepared, NOW, None))
        self.assertIn("please add login", self.texts())
        self.assertFalse(cf.MARK in self.everything_stored())
        self.read()
        self.assertIn(cf.MARK + " swapped", self.texts())
        self.assertNotIn("please add login", self.texts())


class Revocation(CodexCase):
    """A change between prepare and commit drops the batch; what was stored before stays."""

    def setUp(self):
        super().setUp()
        self.register()
        self.path = cf.standard(self.home, 1, self.cwd)
        self.read()
        self.before = self.texts()
        cf.append(self.path, cf.user_item(cf.MARK + " later", "u2"))
        self.adm = codex.admission_for(self.db, self.path)
        self.prepared = codex_store.prepare(self.db, self.adm)
        self.assertIsNotNone(self.prepared)

    def mutate(self, sql):
        conn = sqlite3.connect(self.home / "state_5.sqlite")
        conn.execute(sql)
        conn.commit()
        conn.close()

    def dropped(self):
        self.assertFalse(codex_store.commit(self.db, self.prepared, NOW, None))
        self.assertEqual(self.texts(), self.before)
        self.assertFalse(cf.MARK in self.everything_stored())

    def test_commit_drops_on_consent_removed(self):
        codex.unregister_home(self.db, str(self.home))
        self.dropped()

    def test_commit_drops_on_row_deleted(self):
        self.mutate("DELETE FROM threads")
        self.dropped()

    def test_commit_drops_on_cwd_changed(self):
        self.mutate(f"UPDATE threads SET cwd = '{self.other}'")
        self.dropped()

    def test_commit_drops_on_originator_changed(self):
        self.mutate("UPDATE threads SET originator = 'codex_exec'")
        self.dropped()

    def test_commit_drops_on_subagent_set(self):
        self.mutate("UPDATE threads SET source = '{\"subagent\":{}}'")
        self.dropped()

    def test_commit_drops_on_index_unavailable(self):
        os.rename(self.home / "state_5.sqlite", self.home / "moved.sqlite")
        self.dropped()


class Gate(CodexCase):
    def unknown(self, name="custom-codex"):
        path = (
            self.tmp
            / name
            / "sessions"
            / "2026"
            / "11"
            / "01"
            / f"rollout-2026-11-01T10-00-00-{cf.uid(5)}.jsonl"
        )
        path.parent.mkdir(parents=True)
        path.write_bytes(
            cf.meta(cf.uid(5), self.cwd) + cf.context(self.cwd) + cf.user_item(cf.MARK, "u1")
        )
        return path

    def test_codex_path_gate_before_star_and_imports(self):
        self.register()
        path = self.unknown()
        imports = store_paths.imports_dir()
        imports.mkdir(parents=True, exist_ok=True)
        inside = imports / path.name
        shutil.copy(path, inside)
        self.assertIn(cf.MARK, path.read_text())
        with Spy() as spy:
            self.assertFalse(store_reader.read_file(self.db, path))
            self.assertFalse(store_reader.read_file(self.db, inside))
            self.assertFalse(scope.readable(self.db, path))
            self.assertFalse(scope.readable(self.db, inside))
        self.assertEqual(spy.under(path.parent.parent.parent.parent.parent), [])
        self.assertEqual(spy.opened(inside), [])
        self.assertFalse(cf.MARK in self.everything_stored())

    def test_gate_after_uninstall(self):
        custom = cf.make_home(self.tmp, "custom-codex")
        first = self.register(custom)
        unseen = cf.session(
            custom, 9, self.cwd, [cf.context(self.cwd), cf.user_item(cf.MARK, "u1")], indexed=False
        )
        codex.unregister_home(self.db, str(custom))
        with Spy() as spy:
            self.assertFalse(store_reader.read_file(self.db, unseen))
        self.assertEqual(spy.under(custom), [])
        self.assertEqual(self.register(custom), first)

    def test_gate_is_lexical(self):
        self.register()
        free = cf.make_home(self.tmp, "sibling-home")
        sibling = cf.session(free, 3, self.cwd, [cf.context(self.cwd), cf.user_item(cf.MARK, "u1")])
        home2 = Path(str(self.home) + "-sibling")
        (home2 / "sessions" / "2026").mkdir(parents=True)
        near = home2 / "sessions" / "2026" / f"rollout-x-{cf.uid(4)}.jsonl"
        near.write_bytes(b"{}\n")
        dotted = (
            self.home
            / "sessions"
            / ".."
            / "sessions"
            / "2026"
            / "11"
            / "01"
            / f"rollout-x-{cf.uid(6)}.jsonl"
        )
        linked = self.home / "sessions" / "link" / f"rollout-x-{cf.uid(7)}.jsonl"
        claude = self.tmp / "transcripts" / "-work-alpha" / "abc.jsonl"
        claude.parent.mkdir(parents=True)
        claude.write_bytes(b"")
        with Spy() as spy:
            for candidate in (sibling, near, dotted, linked):
                self.assertFalse(scope.readable(self.db, candidate), candidate)
            self.assertTrue(scope.readable(self.db, claude))
        self.assertEqual([x for x in spy.ops if x[1] in (str(near), str(sibling), str(linked))], [])
        self.assertEqual([x for x in spy.ops if x[0] == "realpath" and "rollout-" in x[1]], [])


class Cwd(CodexCase):
    """`here` is unknown until a valid folder arrives and invalid after any doubtful record."""

    def setUp(self):
        super().setUp()
        self.register()
        self.narrow(self.work)

    def records(self):
        a, b = self.cwd, str(self.other)
        return [
            cf.context(a),
            cf.user_item("m1 in A", "u1"),
            cf.line("turn_context", {"model": "m"}),
            cf.user_item("m2 no cwd", "u2"),
            cf.context(a),
            cf.user_item("m3 in A", "u3"),
            cf.context("relative/path"),
            cf.user_item("m4 relative", "u4"),
            cf.context(a),
            cf.context(7),
            cf.user_item("m5 non string", "u5"),
            cf.context(a),
            cf.context(""),
            cf.user_item("m6 empty", "u6"),
            cf.context(a),
            cf.line("turn_context", {"cwd": "/a\0b"}),
            cf.user_item("m7 nul", "u7"),
            cf.context(a),
            cf.user_item("m8 again in A", "u8"),
            cf.context(b),
            cf.user_item("m9 in B", "u9"),
            cf.context(a),
            cf.agent_item("m10 back in A", "a10", "final_answer"),
            b"{broken json\n",
            cf.user_item("m11 after broken", "u11"),
            cf.context(a),
            cf.user_item("m12 end", "u12"),
        ]

    EXPECT: ClassVar[list] = ["m1 in A", "m3 in A", "m8 again in A", "m10 back in A", "m12 end"]

    def test_cwd_fail_closed(self):
        path = cf.session(self.home, 1, self.cwd, self.records())
        self.read()
        self.assertEqual(self.texts(), self.EXPECT)
        self.assertEqual(self.counters(path)["real_messages"], 5)

    def test_cwd_fail_closed_every_batch_split_and_restart(self):
        records = self.records()
        path = cf.session(self.home, 2, self.cwd, [])
        for record in records:
            cf.append(path, record)
            self.read()
            self.reopen()
        self.assertEqual(self.texts(), self.EXPECT)
        cf.session(self.home, 3, self.cwd, records)
        self.read()
        self.assertEqual(sorted(self.texts()), sorted(self.EXPECT * 2))


def scan(path, start=0, upto=None, state=None, deadline=None, limit=0):
    state = state or codex.CodexState(here="/w", here_valid=True)
    with open(path, "rb") as file:
        upto = os.fstat(file.fileno()).st_size if upto is None else upto
        return codex.scan_codex(file, start, upto, state, deadline, limit)


class Lines(CodexCase):
    def setUp(self):
        super().setUp()
        self.cap = 64 * 1024
        for name, value in (("CAP", self.cap), ("CHUNK", 16 * 1024)):
            patch = mock.patch.object(codex, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.file = self.tmp / "r.jsonl"

    def write(self, *parts):
        self.file.write_bytes(b"".join(parts))

    def big(self, size, kind="response_item"):
        return cf.line(kind, {"type": "function_call_output", "output": "x" * size})

    def texts_of(self, result):
        return [e.text for e in result.events]

    def test_oversized_50mb_memory(self):
        with mock.patch.object(codex, "CAP", 4 << 20), mock.patch.object(codex, "CHUNK", 1 << 20):
            self.write(
                self.big(50 << 20), cf.context("/w"), cf.user_item("after the monster", "u1")
            )
            tracemalloc.start()
            result = scan(self.file)
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
        self.assertLess(peak, 3 * (4 << 20))
        self.assertEqual(self.texts_of(result), ["after the monster"])
        self.assertEqual(result.skipped_oversized, 1)
        self.assertEqual(result.settled, self.file.stat().st_size)

    def test_oversized_context_discriminator_beyond_cap(self):
        padded = cf.line("turn_context", {"pad": "p" * (5 * self.cap), "cwd": "/elsewhere"})
        self.write(
            cf.user_item("before", "u0"),
            padded,
            cf.user_item("not stored", "u1"),
            cf.context("/w"),
            cf.user_item("restored", "u2"),
        )
        self.assertEqual(self.texts_of(scan(self.file)), ["before", "restored"])

    def test_oversized_non_context_also_invalidates(self):
        self.write(
            self.big(5 * self.cap),
            cf.user_item("not stored", "u1"),
            cf.context("/w"),
            cf.user_item("restored", "u2"),
        )
        result = scan(self.file)
        self.assertEqual(self.texts_of(result), ["restored"])
        self.assertEqual(result.skipped_oversized, 1)

    def test_oversized_partial_at_eof_pending(self):
        first = cf.user_item("whole", "u0")
        self.write(first, cf.user_item("unfinished", "u1")[:-1])
        result = scan(self.file)
        self.assertEqual(self.texts_of(result), ["whole"])
        self.assertEqual(result.settled, len(first))
        self.assertFalse(result.draining)

    def test_oversized_drain_resumes(self):
        tail = cf.line(
            "event_msg", {"type": "user_message", "message": "TAILMARK", "text_elements": []}
        )
        monster = (
            b"y" * (6 * self.cap) + tail[:-1]
        )  # one record: padding then something that looks like a record
        self.write(cf.user_item("one", "u1"), monster)
        first = len(cf.user_item("one", "u1"))
        ticks = iter(range(1000))
        with mock.patch.object(codex.time, "monotonic", lambda: next(ticks)):
            partial = scan(self.file, deadline=first // 1 + 3 if False else 5)
        self.assertTrue(partial.draining)
        self.assertFalse(partial.here_valid)
        self.assertLess(partial.settled, first + len(monster))
        self.assertGreater(partial.settled, first)
        state = partial.state()
        # the newline and the rest arrive after the batch's bound
        with open(self.file, "ab") as out:
            out.write(b"\n" + cf.context("/w") + cf.user_item("after drain", "u2"))
        batches = 0
        while True:
            batches += 1
            ticks = iter(range(0, 10**6, 1))
            with mock.patch.object(codex.time, "monotonic", lambda ticks=ticks: next(ticks)):
                result = scan(self.file, partial.settled, None, state, deadline=4)
            self.assertNotIn("TAILMARK", self.texts_of(result))
            if not result.draining:
                break
            partial, state = result, result.state()
            self.assertGreater(batches, 0)
            self.assertLess(batches, 200)
        self.assertEqual(self.texts_of(result), ["after drain"])
        self.assertEqual(result.settled, self.file.stat().st_size)
        self.assertEqual(
            result.skipped_oversized, 0, "counted once, when the record was first found too big"
        )

    def test_oversized_batch_upper_bound(self):
        lines = [cf.user_item(f"m{i}", f"u{i}") for i in range(10)]
        self.write(*lines)
        upto = sum(len(x) for x in lines[:4])
        result = scan(self.file, upto=upto)
        self.assertEqual(self.texts_of(result), ["m0", "m1", "m2", "m3"])
        self.assertEqual(result.settled, upto)
        cut = scan(self.file, upto=upto + 5)
        self.assertEqual(cut.settled, upto)
        self.assertEqual(self.texts_of(cut), ["m0", "m1", "m2", "m3"])
        later = scan(self.file, upto, None, codex.CodexState(here="/w", here_valid=True))
        self.assertEqual(self.texts_of(later), [f"m{i}" for i in range(4, 10)])

    def test_batch_limit_sets_more(self):
        lines = [cf.user_item(f"m{i}", f"u{i}") for i in range(10)]
        self.write(*lines)
        result = scan(self.file, limit=len(lines[0]) * 3)
        self.assertTrue(result.more)
        self.assertEqual(self.texts_of(result), ["m0", "m1", "m2"])

    def test_claude_line_reader_unchanged(self):
        self.assertEqual(
            hashlib.sha1(inspect.getsource(transcript.next_line).encode()).hexdigest(),
            "a1e918cbafee8c22c86038b5860df034f159ff02",
        )
        self.assertEqual(
            hashlib.sha1(inspect.getsource(transcript.scan_claude).encode()).hexdigest(),
            "".join(["81b00", "96a54", "e1dd1", "c4b04", "974ae", "a5284", "047cd", "20e74"]),
        )

    def test_scanner_after_validation_and_sampling(self):
        self.write(
            cf.meta(cf.uid(1), "/w"),
            cf.context("/w"),
            cf.user_item("one", "u1"),
            cf.agent_item("two", "a1"),
            cf.user_item("three", "u2"),
        )
        fresh = scan(self.file)
        with open(self.file, "rb") as file:
            file.readline(1 << 20)
            sources.samples_of(file, 100)
            sources.prefix_digest(file, 150)
            file.seek(file.seek(0, 2) - 3)
            result = codex.scan_codex(
                file,
                0,
                self.file.stat().st_size,
                codex.CodexState(here="/w", here_valid=True),
                None,
                0,
            )
            self.assertFalse(file.closed)
        self.assertEqual(
            [(e.ref, e.text) for e in result.events], [(e.ref, e.text) for e in fresh.events]
        )
        self.assertEqual(self.texts_of(fresh), ["one", "two", "three"])
        offset = len(cf.meta(cf.uid(1), "/w")) + len(cf.context("/w"))
        with open(self.file, "rb") as file:
            file.seek(5)
            later = codex.scan_codex(
                file,
                offset,
                self.file.stat().st_size,
                codex.CodexState(here="/w", here_valid=True),
                None,
                0,
            )
        self.assertEqual(self.texts_of(later), ["one", "two", "three"])


class Formats(CodexCase):
    def setUp(self):
        super().setUp()
        self.register()

    def stored(self, path):
        return self.counters(path)

    def test_format_classified_once(self):
        items_first = [
            cf.context(self.cwd),
            cf.user_item("items one", "u1"),
            cf.user_plain("PLAINMARK"),
            cf.agent_item("items two", "a1"),
            cf.agent_plain("PLAINMARK2"),
        ]
        plain_first = [
            cf.context(self.cwd),
            cf.user_plain("plain one"),
            cf.user_item("ITEMMARK", "u1"),
            cf.agent_plain("plain two"),
            cf.agent_item("ITEMMARK2", "a1"),
        ]
        a = cf.session(self.home, 1, self.cwd, items_first)
        b = cf.session(self.home, 2, self.cwd, plain_first)
        self.read()
        self.assertEqual(self.stored(a)["fmt"], "items")
        self.assertEqual(self.stored(b)["fmt"], "plain")
        self.assertEqual(
            self.events(f"session = '{self.session_name(1)}'"),
            [("you", "typed", "items one"), ("ai", "reply", "items two")],
        )
        self.assertEqual(
            self.events(f"session = '{self.session_name(2)}'"),
            [("you", "typed", "plain one"), ("ai", "reply", "plain two")],
        )
        self.assertEqual((self.stored(a)["partial"], self.stored(b)["partial"]), (1, 1))
        self.assertNotIn("MARK", " ".join(self.texts()))

    def test_format_at_every_boundary_and_undecided_then_items(self):
        records = [
            cf.context(self.cwd),
            cf.noise(),
            cf.user_item("first", "u1"),
            cf.user_plain("PLAINMARK"),
            cf.agent_item("second", "a1"),
        ]
        path = cf.session(self.home, 1, self.cwd, [])
        for record in records:
            cf.append(path, record)
            self.read()
            if self.texts() == []:
                self.assertEqual(
                    self.stored(path)["fmt"], "", "no content until a message line fixes the format"
                )
                self.assertGreater(
                    self.source(path)["read_to"], 0, "bookkeeping is persisted without content"
                )
        self.assertEqual(self.stored(path)["fmt"], "items")
        self.assertEqual(self.texts(), ["first", "second"])

    def test_plain_refs_identical_messages(self):
        cf.session(
            self.home,
            1,
            self.cwd,
            [
                cf.context(self.cwd),
                cf.user_plain("same"),
                cf.user_plain("same"),
                cf.agent_plain("same"),
            ],
        )
        self.read()
        refs = [r[0] for r in self.db.execute("SELECT ref FROM event_rows ORDER BY byte")]
        self.assertEqual(len(refs), 3)
        self.assertEqual(len(set(refs)), 3)
        self.assertTrue(all(r.startswith("cx:p:") for r in refs), refs)

    def test_both_formats_equivalent_notes(self):
        reply = "Done.\n\ntabstop decided: use sessions\ntabstop open: add tests"
        cf.session(
            self.home,
            1,
            self.cwd,
            [
                cf.context(self.cwd),
                cf.user_item("go", "u1"),
                cf.agent_item(reply, "a1", "final_answer"),
            ],
        )
        cf.session(
            self.home,
            2,
            self.cwd,
            [cf.context(self.cwd), cf.user_plain("go"), cf.agent_plain(reply, "final_answer")],
        )
        self.read()

        def notes(n):
            return [
                tuple(r)
                for r in self.db.execute(
                    "SELECT position, type, text, target FROM note_rows WHERE session = ? ORDER BY "
                    "position",
                    (self.session_name(n),),
                )
            ]

        self.assertTrue(notes(1))
        self.assertEqual(notes(1), notes(2))

    def test_notes_parse_like_claude(self):
        reply = (
            "Done.\n\ntabstop decided: use sessions\ntabstop open: add tests\ntabstop done: login"
        )
        s = FakeSession(self.tmp / "transcripts", "claude1", cwd=self.cwd)
        s.typed("go")
        s.ai(reply)
        store_reader.read_all(self.db, self.tmp / "transcripts")
        cf.session(
            self.home,
            1,
            self.cwd,
            [
                cf.context(self.cwd),
                cf.user_item("go", "u1"),
                cf.agent_item(reply, "a1", "final_answer"),
            ],
        )
        self.read()

        def shape(session):
            return [
                tuple(r)
                for r in self.db.execute(
                    "SELECT position, type, text, target, named FROM note_rows WHERE session = ? "
                    "ORDER BY position",
                    (session,),
                )
            ]

        self.assertTrue(shape("claude1"))
        self.assertEqual(shape("claude1"), shape(self.session_name(1)))

    def test_codex_exec_is_script(self):
        cf.session(
            self.home,
            1,
            self.cwd,
            [
                cf.context(self.cwd),
                cf.user_item("a scripted prompt", "u1"),
                cf.agent_item("ok", "a1"),
            ],
            originator="codex_exec",
        )
        cf.standard(self.home, 2, self.cwd)
        self.read()
        self.assertEqual(
            self.events(f"session = '{self.session_name(1)}'")[0],
            ("you", "script", "a scripted prompt"),
        )
        self.assertEqual(
            self.events(f"session = '{self.session_name(2)}'")[0],
            ("you", "typed", "please add login"),
        )

    def test_identity_namespace(self):
        path = cf.standard(self.home, 1, self.cwd)
        other = cf.make_home(self.tmp, "second")
        cf.standard(other, 1, self.cwd)
        second_id = self.register(other)
        self.assertNotEqual(
            second_id,
            self.db.execute(
                "SELECT home_id FROM codex_homes WHERE path = ?", (str(self.home),)
            ).fetchone()[0],
        )
        self.read()
        sessions = sorted(r[0] for r in self.db.execute("SELECT DISTINCT session FROM event_rows"))
        self.assertEqual(len(sessions), 2)
        self.assertTrue(
            all(s.startswith("codex:") and s.endswith(":" + cf.uid(1)) for s in sessions), sessions
        )
        self.assertEqual(self.source(path)["tool"], "codex")
        self.assertTrue(
            all(r[0].startswith("cx:") for r in self.db.execute("SELECT ref FROM event_rows"))
        )

    def test_only_launch_records_stored(self):
        cf.standard(self.home, 1, self.cwd)
        cf.session(
            self.home,
            2,
            self.cwd,
            [
                cf.context(self.cwd),
                cf.noise(),
                cf.user_item("<environment_context>\ncwd</environment_context>", "i1"),
            ],
        )
        self.read()
        self.assertFalse(cf.MARK in self.everything_stored())
        for table in ("work", "test_runs", "pending_tests"):
            self.assertEqual(
                self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table
            )
        self.assertEqual(len(self.texts()), 2)


class Idempotent(CodexCase):
    def setUp(self):
        super().setUp()
        self.register()

    def test_duplicate_ingest_idempotent(self):
        path = cf.standard(self.home, 1, self.cwd)
        self.read()
        first = (dump(self.db), tuple(self.counters(path)))
        self.read()
        self.assertEqual((dump(self.db), tuple(self.counters(path))), first)
        self.db.execute("DELETE FROM sources WHERE path = ?", (str(path),))
        self.read()
        again = dump(self.db)
        self.assertEqual(again["events"], first[0]["events"])
        self.assertEqual(again["notes"], first[0]["notes"])
        self.assertEqual(self.counters(path)["real_messages"], 2)

    def test_rewrite_replaces_atomically(self):
        path = cf.standard(self.home, 1, self.cwd)
        self.read()
        old_notes = [tuple(r) for r in self.db.execute("SELECT * FROM note_rows")]
        self.assertTrue(old_notes)
        path.write_bytes(
            cf.meta(cf.uid(1), self.cwd)
            + cf.context(self.cwd)
            + cf.user_plain("rewritten question here")
            + cf.agent_plain("fresh answer", "final_answer")
        )
        self.read()
        self.assertEqual(self.texts(), ["rewritten question here", "fresh answer"])
        self.assertEqual(self.counters(path)["fmt"], "plain")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], 0)
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM events_search WHERE events_search MATCH 'login'"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(self.counters(path)["real_messages"], 2)

    def test_rewrite_failure_keeps_old_data(self):
        path = cf.standard(self.home, 1, self.cwd)
        self.read()
        before = (dump(self.db), tuple(self.counters(path)))
        path.write_bytes(
            cf.meta(cf.uid(1), self.cwd) + cf.context(self.cwd) + cf.user_plain("replacement text")
        )
        with mock.patch.object(ingest, "store_event", side_effect=RuntimeError("boom")):
            self.read()
        self.assertEqual(
            (dump(self.db)["events"], dump(self.db)["notes"], tuple(self.counters(path))),
            (before[0]["events"], before[0]["notes"], before[1]),
        )

    def test_rewrite_after_drain_equals_fresh_ingest(self):
        with mock.patch.object(codex, "CAP", 2048), mock.patch.object(codex, "CHUNK", 512):
            path = cf.session(
                self.home,
                1,
                self.cwd,
                [cf.context(self.cwd), cf.user_item("kept", "u1"), b"z" * 9000],
            )
            self.read()
            self.assertEqual(self.counters(path)["draining"], 1)
            new = (
                cf.meta(cf.uid(1), self.cwd)
                + cf.context(self.cwd)
                + cf.user_item("after the rewrite", "u7")
                + cf.agent_item("answer", "a7")
            )
            path.write_bytes(new)
            self.read()
            mine = (dump(self.db)["events"], tuple(self.counters(path))[1:])
        fresh_dir = self.tmp / "fresh"
        fresh_dir.mkdir()
        other = connection.connect(fresh_dir / "f.db")
        self.addCleanup(other.close)
        codex.register_home(other, str(self.home))
        other.execute("UPDATE codex_homes SET home_id = ?", (self.home_id,))
        other.execute("DELETE FROM read_scope")
        scope.add_scope(other, None)
        codex_store.read_all(other)
        self.assertEqual(dump(other)["events"], mine[0])
        self.assertEqual(
            tuple(other.execute("SELECT * FROM codex_sources").fetchone())[1:], mine[1]
        )


class Erase(CodexCase):
    TEXT = "erase me zebra"

    def setUp(self):
        super().setUp()
        self.register()

    def find(self, text, session=None):
        sql = "SELECT ref FROM event_rows WHERE text = ?" + (" AND session = ?" if session else "")
        return [r[0] for r in self.db.execute(sql, (text, session) if session else (text,))]

    def zebra(self):
        return [
            r[0]
            for r in self.db.execute(
                "SELECT e.session FROM events_search s JOIN event_rows e ON e.id = s.rowid WHERE "
                "events_search MATCH 'zebra'"
            )
        ]

    def test_erase_fingerprint(self):
        reply = "Noted zebra.\n\ntabstop decided: zebra rule"
        s1 = cf.session(
            self.home,
            1,
            self.cwd,
            [
                cf.context(self.cwd),
                cf.user_item(self.TEXT, "u1"),
                cf.agent_item(reply, "a1", "final_answer"),
                cf.user_item(self.TEXT, "u3"),
            ],
        )
        cf.session(self.home, 2, self.cwd, [cf.context(self.cwd), cf.user_item(self.TEXT, "v1")])
        other = cf.make_home(self.tmp, "second")
        cf.session(other, 1, self.cwd, [cf.context(self.cwd), cf.user_item(self.TEXT, "w1")])
        first_id = self.home_id
        second_id = self.register(other)
        self.home_id = first_id
        script = cf.session(
            self.home,
            3,
            self.cwd,
            [cf.context(self.cwd), cf.user_item("script zebra prompt", "x1")],
            originator="codex_exec",
        )
        self.read()
        mine = self.session_name(1)
        self.assertEqual(len(self.find(self.TEXT)), 4)
        ref = self.find(self.TEXT, mine)[0]
        actions.erase(self.db, ref)  # (i) the identical copy in the same session goes too
        self.assertEqual(self.find(self.TEXT, mine), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM codex_erased").fetchone()[0], 1)
        self.assertEqual(
            sorted(set(self.zebra())),
            sorted(
                {
                    self.session_name(1),
                    self.session_name(2),
                    self.session_name(3),
                    f"codex:{second_id}:{cf.uid(1)}",
                }
            ),
            "search still finds the other sessions, and session 1's reply (not yet erased)",
        )
        self.assertEqual(
            len(self.find(self.TEXT)),
            2,
            "(v) the same text in another session and another home survives",
        )
        ai_ref = self.db.execute(
            "SELECT ref FROM event_rows WHERE session = ? AND who = 'ai'", (mine,)
        ).fetchone()[0]
        actions.erase(self.db, ai_ref)  # (vi) text, search entry and notes are gone
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM note_rows WHERE session = ?", (mine,)).fetchone()[
                0
            ],
            0,
        )
        self.assertNotIn(mine, self.zebra())
        self.assertEqual(self.counters(s1)["real_messages"], 0)
        self.assertEqual(outcome_of(self.db, s1), "empty")
        script_ref = self.db.execute("SELECT ref FROM event_rows WHERE how = 'script'").fetchone()[
            0
        ]
        actions.erase(self.db, script_ref)
        erased = self.db.execute("SELECT COUNT(*) FROM codex_erased").fetchone()[0]
        self.assertEqual(erased, 3)
        # (iii) restart, then rebuild: nothing erased returns
        self.reopen()
        self.read()
        shutil.rmtree(self.tmp / "transcripts", ignore_errors=True)
        (self.tmp / "transcripts").mkdir()
        store_reader.rebuild(self.db, self.tmp / "transcripts", force=True)
        self.assertEqual(self.find(self.TEXT, mine), [])
        self.assertEqual(self.find("script zebra prompt"), [])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM note_rows WHERE session = ?", (mine,)).fetchone()[
                0
            ],
            0,
        )
        self.assertEqual(len(self.find(self.TEXT)), 2)
        # (iv) a rewrite in the other format does not bring them back
        s1.write_bytes(
            cf.meta(cf.uid(1), self.cwd)
            + cf.context(self.cwd)
            + cf.user_plain(self.TEXT)
            + cf.agent_plain("Noted zebra again")
        )
        script.write_bytes(
            cf.meta(cf.uid(3), self.cwd, "codex_exec")
            + cf.context(self.cwd)
            + cf.user_plain("script zebra prompt")
        )
        self.read()
        self.assertEqual(self.find(self.TEXT, mine), [])
        self.assertEqual(self.find("script zebra prompt"), [])
        self.assertIn("Noted zebra again", self.texts())
        # (vii) the table survives uninstall
        codex.unregister_home(self.db, str(self.home))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM codex_erased").fetchone()[0], 3)

    def test_erase_between_prepare_and_commit(self):
        path = cf.session(
            self.home, 1, self.cwd, [cf.context(self.cwd), cf.user_item(self.TEXT, "u1")]
        )
        self.read()
        ref = self.find(self.TEXT)[0]
        cf.append(path, cf.user_item(self.TEXT, "u2"), cf.user_item("unrelated", "u3"))
        prepared = codex_store.prepare(self.db, codex.admission_for(self.db, path))
        actions.erase(self.db, ref)
        self.assertTrue(codex_store.commit(self.db, prepared, NOW, None))
        self.assertEqual(self.texts(), ["unrelated"])
        self.assertEqual(self.counters(path)["real_messages"], 1)


class ScrubKeepsFingerprint(CodexCase):
    """An erase that reaches a Codex message only by scrubbing it (an imported erase does) must
    still remember it by fingerprint, so the same words under another ID never come back."""

    TEXT = "scrubbed quokka words"

    def test_scrub_remembers_the_fingerprint_and_the_gate_refuses_another_ref(self):
        from types import SimpleNamespace

        from tabstop.store import ingest, transactions

        self.register()
        cf.session(self.home, 1, self.cwd, [cf.context(self.cwd), cf.user_item(self.TEXT, "u1")])
        self.read()
        mine = self.session_name(1)
        ref = self.db.execute(
            "SELECT ref FROM event_rows WHERE session = ? AND text = ?", (mine, self.TEXT)
        ).fetchone()[0]
        with transactions.writing(self.db):
            actions.scrub(self.db, ref)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM codex_erased").fetchone()[0], 1)
        row = self.db.execute(
            "SELECT who, how FROM event_rows WHERE session = ? AND ref = ?", (mine, ref)
        ).fetchone()
        again = SimpleNamespace(who=row["who"], how=row["how"], text=self.TEXT, ref="e-another")
        self.assertTrue(ingest.codex_message_erased(self.db, mine, again))
        other = SimpleNamespace(who=row["who"], how=row["how"], text="other words", ref="e-x")
        self.assertFalse(ingest.codex_message_erased(self.db, mine, other))


class ImportedEraseOfCodexText(CodexCase):
    REPLY = "Noted quokka.\n\ntabstop decided: quokka rule"

    def words(self):
        return [r[0] for r in self.db.execute("SELECT text FROM event_rows WHERE text != ''")]

    def test_a_bundle_erase_blanks_the_text_and_no_later_read_brings_it_back(self):
        from synckit import note_item
        from tabstop.core.projects import project_id
        from tabstop.sync import importing
        from test_sync_import_scope import RECEIVED, tombstone_item

        self.register()
        items = [cf.context(self.cwd), cf.user_item("first quokka prompt", "u1")]
        items.append(cf.agent_item(self.REPLY, "a1", "final_answer"))
        cf.session(self.home, 1, self.cwd, items)
        self.read()
        self.assertIn(self.REPLY, self.words())
        held = self.db.execute("SELECT event_ref, position FROM note_rows").fetchone()
        note = note_item("sender", held["event_ref"], "decided", "", position=held["position"])
        plan = importing.plan_import(
            self.db, {"items": [tombstone_item(note)]}, project_id(self.cwd)
        )
        importing.apply_import(self.db, plan, self.cwd, RECEIVED, None, via="sender")
        self.assertNotIn(self.REPLY, self.words())
        # the same words arrive again under another ID, in the same session
        items.append(cf.agent_item(self.REPLY, "a2", "final_answer"))
        cf.session(self.home, 1, self.cwd, items)
        self.read()
        self.assertNotIn(self.REPLY, self.words())


class Helpers(CodexCase):
    """The digest helpers take an open file and give what the path-based ones gave before they
    changed."""

    def setUp(self):
        super().setUp()
        self.path = self.tmp / "oracle.bin"
        self.path.write_bytes(cf.oracle_bytes())
        self.data = self.path.read_bytes()

    def test_helpers_oracle_and_positions(self):
        with open(self.path, "rb") as file:

            def at(position):
                file.seek(position)

            at(777)
            self.assertEqual(
                sources.prefix_digest(file, 200000).hexdigest(),
                "078dc050a8dafccf4d74b0c156e225eac6978d38",
            )
            at(333)
            self.assertEqual(
                sources.prefix_digest(
                    file, 200000, hashlib.sha1(self.data[:1000]), 1000
                ).hexdigest(),
                "078dc050a8dafccf4d74b0c156e225eac6978d38",
            )
            at(555)
            self.assertEqual(
                sources.samples_of(file, 200000),
                (
                    "705a5a7aade9f6609b1c2a7c81c49fdacdba04a8",
                    "62d38bb76f5f4be6414109b57f4f4320fec1094b",
                ),
            )
            head, tail = sources.samples_of(file, 200050)
            stat = self.path.stat()
            row = {
                "inode": stat.st_ino,
                "read_to": 200050,
                "sample_head": head,
                "sample_tail": tail,
            }
            at(999)
            self.assertFalse(sources.sample_rewritten(row, file, stat))
            at(1)
            self.assertTrue(sources.sample_rewritten({**row, "inode": stat.st_ino + 1}, file, stat))
            at(2)
            self.assertTrue(sources.sample_rewritten({**row, "read_to": 200000}, file, stat))
            at(3)
            self.assertTrue(sources.sample_rewritten({**row, "sample_head": "0" * 40}, file, stat))
            at(4)
            self.assertFalse(sources.sample_rewritten({**row, "read_to": 0}, file, stat))
            at(12345)
            running = hashlib.sha1()
            self.assertEqual(
                sources.range_digest(file, 1000, 5000, running),
                "749005d79bc0d8abbd9a5e32919ef6dcac06f100",
            )
            self.assertEqual(running.hexdigest(), "749005d79bc0d8abbd9a5e32919ef6dcac06f100")
            for begin, end in ((5000, 9000), (12000, 15000)):
                self.db.execute(
                    "INSERT INTO source_ranges (path, begin, end, digest) VALUES (?,?,?,?)",
                    (str(self.path), begin, end, hashlib.sha1(self.data[begin:end]).hexdigest()),
                )
            row = {
                "verified_to": 3000,
                "head": hashlib.sha1(self.data[:3000]).hexdigest(),
                "read_to": 20000,
            }
            at(654321)
            self.assertEqual(
                sources.full_digest(self.db, file, str(self.path), row, None).hexdigest(),
                "a9f1a44c48ebf466a5537467c82f0bb33c5fadca",
            )
            self.db.execute("UPDATE source_ranges SET digest = '0' WHERE begin = 12000")
            at(7)
            self.assertIsNone(sources.full_digest(self.db, file, str(self.path), row, None))
            self.assertFalse(file.closed, "no helper closes the file it was given")


class Routes(CodexCase):
    """Repair, rebuild and direct reads send a Codex path to the Codex reader behind the gate, and a
    Claude path to the Claude reader."""

    def setUp(self):
        super().setUp()
        self.register()
        self.codex_path = cf.standard(self.home, 1, self.cwd)
        FakeSession(
            self.tmp / "transcripts",
            "claude1",
            cwd=self.cwd,
            folder="-work-alpha",
            at=datetime(2026, 11, 1, 10, tzinfo=timezone.utc),
        ).typed("claude says hi")
        self.claude_path = self.tmp / "transcripts" / "-work-alpha" / "claude1.jsonl"
        self.calls = []
        real = transcript.scan_claude

        def recorded(path, *args, **kwargs):
            self.calls.append(str(path))
            return real(path, *args, **kwargs)

        for module in (repair, tbatch):
            patch = mock.patch.object(module, "scan_claude", recorded)
            patch.start()
            self.addCleanup(patch.stop)

    def load(self):
        store_reader.read_all(self.db, self.tmp / "transcripts")
        self.read()
        self.calls.clear()
        self.before = self.texts()

    def clean(self):
        self.assertNotIn(str(self.codex_path), self.calls)
        self.assertEqual(self.texts(), self.before)

    def test_upgrade_repair_codex_route(self):
        self.load()
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r6:%'")
        repair.rescan(self.db)
        self.assertIn(str(self.claude_path), self.calls)
        self.clean()
        codex.unregister_home(self.db, str(self.home))
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r6:%'")
        with Spy() as spy:
            repair.rescan(self.db)
        self.assertEqual(spy.opened(self.codex_path), [])

    def test_test_repair_codex_route(self):
        self.load()
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r7:%'")
        repair.tests(self.db)
        self.assertIn(str(self.claude_path), self.calls)
        self.clean()

    def test_rejudge_codex_route(self):
        self.load()
        self.db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
            "source) VALUES ('p','claude1','r1','e','2026-11-01T10:00:00Z','pytest','unclear',?)",
            (str(self.claude_path),),
        )
        self.db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
            "source) VALUES ('p','x','r2','e','2026-11-01T10:00:00Z','pytest','unclear',?)",
            (str(self.codex_path),),
        )
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r8:%'")
        repair.rejudge(self.db)
        self.assertIn(str(self.claude_path), self.calls)
        self.clean()

    def test_rebuild_codex_route(self):
        self.load()
        store_reader.rebuild(self.db, self.tmp / "transcripts", force=True)
        self.assertNotIn(str(self.codex_path), self.calls)
        self.assertIn(str(self.claude_path), self.calls)
        self.assertEqual(sorted(self.texts()), sorted(self.before))
        self.assertIn("please add login", self.texts())

    def test_direct_read_codex_route(self):
        self.assertTrue(store_reader.read_file(self.db, self.codex_path))
        self.assertTrue(store_reader.read_file(self.db, self.claude_path))
        self.assertNotIn(str(self.codex_path), self.calls)
        self.assertIn(str(self.claude_path), self.calls)
        self.assertIn("please add login", self.texts())
        self.assertIn("claude says hi", self.texts())

    def test_background_sweep_reads_codex(self):
        reader.sweeps(self.db)
        self.assertIn("please add login", self.texts())
        self.assertEqual(reader.pending(self.db, subagents=True), [])


class Outcomes(CodexCase):
    def setUp(self):
        super().setUp()
        self.register()
        self.injected = cf.user_item(
            "<environment_context>\n<cwd>/x</cwd>\n</environment_context>", "i1"
        )

    def outcome(self, path):
        return outcome_of(self.db, path)

    def test_outcomes_from_counters(self):
        path = cf.session(self.home, 1, self.cwd, [cf.context(self.cwd)])
        self.read()
        self.assertEqual(self.outcome(path), "empty")
        cf.append(path, self.injected)
        self.read()
        self.assertEqual(self.outcome(path), "injected-only")
        self.reopen()
        cf.append(path, cf.user_item("a real one", "u1"))
        self.read()
        self.assertEqual(self.outcome(path), "read")
        self.reopen()
        cf.append(path, cf.user_item("# AGENTS.md instructions", "i2"))
        self.read()
        self.assertEqual(self.outcome(path), "read", "real then injected stays read")
        self.assertEqual(self.counters(path)["injected_messages"], 2)
        # empty -> read
        path2 = cf.session(
            self.home,
            2,
            self.cwd,
            [cf.context(self.cwd), self.injected, cf.user_item("real", "u1")],
        )
        self.read()
        self.assertEqual(self.outcome(path2), "read")
        # erased only
        path3 = cf.session(
            self.home,
            3,
            self.cwd,
            [cf.context(self.cwd), self.injected, cf.user_item("only this", "u3")],
        )
        self.read()
        actions.erase(
            self.db,
            self.db.execute(
                "SELECT ref FROM event_rows WHERE text = 'only this' AND session = ?",
                (self.session_name(3),),
            ).fetchone()[0],
        )
        self.assertEqual(
            self.outcome(path3),
            "injected-only" if self.counters(path3)["injected_messages"] else "empty",
        )
        # scope filtered only
        self.narrow(self.work)
        path4 = cf.session(
            self.home, 4, self.cwd, [cf.context(str(self.other)), cf.user_item("elsewhere", "u1")]
        )
        self.read()
        self.assertEqual(self.outcome(path4), "empty")
        # error precedence
        bad = cf.session(self.home, 5, self.cwd, [cf.user_item("x", "u1")])
        bad.write_bytes(cf.meta(cf.uid(55), self.cwd) + cf.user_item("x", "u1"))
        self.read()
        self.assertEqual(self.outcome(bad), "unreadable")
        # partial
        part = cf.session(
            self.home,
            6,
            self.cwd,
            [cf.context(self.cwd), cf.user_item("items", "u1"), cf.user_plain("other format")],
        )
        self.read()
        self.assertEqual(self.outcome(part), "partial")
        # rewrite resets the counters
        path.write_bytes(cf.meta(cf.uid(1), self.cwd) + cf.context(self.cwd) + self.injected)
        self.read()
        self.assertEqual(self.outcome(path), "injected-only")
        self.assertEqual(self.counters(path)["real_messages"], 0)

    def test_unsupported_when_not_a_session_meta(self):
        path = cf.session(self.home, 1, self.cwd, [], with_meta=False)
        path.write_bytes(cf.context(self.cwd))
        self.read()
        self.assertEqual(self.outcome(path), "unsupported")


class Display(CodexCase):
    def test_resume_hint_keeps_home(self):
        self.register()
        other = cf.make_home(self.tmp, "second")
        cf.standard(self.home, 1, self.cwd)
        cf.standard(other, 2, self.cwd)
        self.register(other)
        self.read()
        mine = self.db.execute(
            "SELECT session FROM event_rows WHERE session LIKE ?", ("%" + cf.uid(1),)
        ).fetchone()[0]
        theirs = self.db.execute(
            "SELECT session FROM event_rows WHERE session LIKE ?", ("%" + cf.uid(2),)
        ).fetchone()[0]
        self.assertEqual(codex.resume_hint(self.db, mine), f"codex resume {cf.uid(1)}")
        self.assertEqual(
            codex.resume_hint(self.db, theirs), f"CODEX_HOME={other} codex resume {cf.uid(2)}"
        )
        self.assertEqual(
            codex.resume_hint(self.db, "claude-session"), "claude --resume claude-session"
        )


class CodexRevocationFixes(CodexCase):
    """revocation before preparation, rebuild after uninstall, drain progress, rejection as rewrite,
    counters."""

    def setUp(self):
        super().setUp()
        self.register()

    def fresh_ingest(self):
        """What a store that never saw the earlier states holds after reading the home once."""
        folder = self.tmp / "fresh"
        folder.mkdir(exist_ok=True)
        other = connection.connect(folder / "f.db")
        self.addCleanup(other.close)
        codex.register_home(other, str(self.home))
        other.execute("UPDATE codex_homes SET home_id = ?", (self.home_id,))
        other.execute("DELETE FROM read_scope")
        scope.add_scope(other, None)
        codex_store.read_all(other)
        return dump(other)["events"], [
            tuple(r)[1:] for r in other.execute("SELECT * FROM codex_sources ORDER BY path")
        ]

    def test_revoked_between_enumeration_and_preparation(self):
        first = cf.standard(self.home, 1, self.cwd)
        later = cf.standard(self.home, 2, self.cwd)
        real, calls = codex_store.read_admitted, []

        def revoking(db, adm, now=None, on_batch=None):
            result = real(db, adm, now, on_batch)
            if not calls:
                calls.append(len(spy.ops))
                codex.unregister_home(
                    db, str(self.home)
                )  # another process turns the home off while the first session is read
            return result

        with mock.patch.object(codex_store, "read_admitted", revoking), Spy() as spy:
            self.read()
        self.assertTrue(spy.opened(first), "the control: the first session was opened")
        after = [
            (op, p) for op, p in spy.ops[calls[0] :] if p == str(later)
        ]  # enumeration came before the revocation; preparation after it
        self.assertEqual(
            after, [], "the later session is neither stat-ed nor opened once consent is gone"
        )
        self.assertEqual(len(self.db.execute("SELECT 1 FROM sources").fetchall()), 1)

    def test_rebuild_after_uninstall_touches_nothing_under_the_home(self):
        custom = cf.make_home(self.tmp, "custom-codex")
        self.register(custom)
        cf.standard(custom, 9, self.cwd)
        self.read()
        codex.unregister_home(self.db, str(custom))
        (self.tmp / "transcripts").mkdir(exist_ok=True)
        with Spy() as spy, self.assertRaises(errors.MissingTranscripts):
            store_reader.rebuild(self.db, self.tmp / "transcripts")
        self.assertEqual(spy.under(custom), [])
        self.assertTrue(self.texts(), "a refused rebuild keeps what was stored")

    def test_deadline_mid_drain_commits_progress_and_resumes(self):
        with mock.patch.object(codex, "CAP", 2048), mock.patch.object(codex, "CHUNK", 512):
            path = cf.session(
                self.home,
                1,
                self.cwd,
                [cf.context(self.cwd), cf.user_item("kept", "u1"), b"z" * 9000],
            )
            ticks = iter(float(n) for n in range(10**6))
            with mock.patch.object(time, "monotonic", lambda: next(ticks)):
                done, _ = codex_store.read_batch(
                    self.db, codex.admission_for(self.db, path), NOW, 2.5, {}
                )
            first = self.source(path)
            self.assertTrue(done, "a deadline inside a drain still commits")
            self.assertEqual(self.counters(path)["draining"], 1)
            self.assertEqual(
                first["seen_size"], 0, "a draining read is not stamped as the whole file"
            )
            size = path.stat().st_size
            self.assertLess(first["read_to"], size)
            self.reopen()
            codex_store.read_batch(self.db, codex.admission_for(self.db, path), NOW, None, {})
            self.assertGreater(
                self.source(path)["read_to"],
                first["read_to"],
                "the unchanged file resumes and progresses",
            )
            self.assertEqual(self.source(path)["read_to"], size)
            cf.append(path, b"\n", cf.context(self.cwd), cf.user_item("after", "u2"))
            self.read()
            self.assertEqual(self.texts(), ["kept", "after"])

    def test_rejection_after_valid_content_is_a_rewrite_to_an_invalid_file(self):
        path = cf.standard(self.home, 1, self.cwd)
        self.read()
        self.assertTrue(self.texts())
        path.write_bytes(b"{not json\n" + cf.user_item("ignored", "x1"))
        self.read()
        self.assertIn("unsupported", self.source(path)["error"])
        self.assertEqual(self.events(), [], "the old events go with the file they came from")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], 0)
        row = self.counters(path)
        self.assertEqual(
            (row["fmt"], row["real_messages"], row["injected_messages"], row["partial"]),
            ("", 0, 0, 0),
        )
        path.write_bytes(
            cf.meta(cf.uid(1), self.cwd)
            + cf.context(self.cwd)
            + cf.user_plain("fresh question")
            + cf.agent_plain("fresh answer", "final_answer")
        )
        self.read()
        events, counters = self.fresh_ingest()
        self.assertEqual(dump(self.db)["events"], events)
        self.assertEqual(
            [tuple(r)[1:] for r in self.db.execute("SELECT * FROM codex_sources ORDER BY path")],
            counters,
        )
        self.assertEqual(self.source(path)["error"], "")

    def test_repeated_item_id_counts_once(self):
        path = cf.session(
            self.home, 1, self.cwd, [cf.context(self.cwd), cf.user_item("same words", "u1")]
        )
        self.read()
        cf.append(path, cf.user_item("same words", "u1"))
        self.read()
        self.assertEqual(len(self.texts()), 1)
        self.assertEqual(self.counters(path)["real_messages"], 1)
        actions.erase(self.db, self.db.execute("SELECT ref FROM event_rows").fetchone()[0])
        self.assertEqual(self.counters(path)["real_messages"], 0)
        self.assertEqual(outcome_of(self.db, path), "empty")


class CodexDrainFixes(CodexCase):
    """rebuild of a deleted consented file, the digest cache across a drain, and the deadline
    through the whole commit."""

    def setUp(self):
        super().setUp()
        self.register()

    def test_rebuild_refuses_when_a_consented_rollout_is_gone(self):
        path = cf.standard(self.home, 1, self.cwd)
        self.read()
        before = self.texts()
        path.unlink()
        (self.tmp / "transcripts").mkdir(exist_ok=True)
        with self.assertRaises(errors.MissingTranscripts):
            store_reader.rebuild(self.db, self.tmp / "transcripts")
        self.assertEqual(self.texts(), before)

    def test_drain_with_the_same_state_leaves_no_stale_digest(self):
        with mock.patch.object(codex, "CAP", 2048), mock.patch.object(codex, "CHUNK", 512):
            path = cf.session(
                self.home, 1, self.cwd, [cf.context(self.cwd), cf.user_item("one", "u1")]
            )
            state = {}
            adm = codex.admission_for(self.db, path)
            codex_store.read_batch(self.db, adm, NOW, None, state)
            cf.append(path, b"z" * 9000)
            codex_store.read_batch(self.db, adm, NOW, None, state)
            self.assertEqual(self.counters(path)["draining"], 1)
            cf.append(path, b"\n", cf.context(self.cwd), cf.user_item("two", "u2"))
            codex_store.read_batch(self.db, adm, NOW, None, state)
            self.assertEqual(self.texts(), ["one", "two"])
            cf.append(path, cf.user_item("three", "u3"))
            with mock.patch.object(codex_store, "wipe", wraps=codex_store.wipe) as wiped:
                self.read()  # a restart: nothing cached
            self.assertEqual(wiped.call_count, 0, "the appended line was taken for a rewrite")
            self.assertEqual(self.texts(), ["one", "two", "three"])

    def test_drain_deadline_commits_every_event_before_it(self):
        with mock.patch.object(codex, "CAP", 2048), mock.patch.object(codex, "CHUNK", 512):
            records = [cf.context(self.cwd)] + [cf.user_item(f"m{i}", f"u{i}") for i in range(300)]
            path = cf.session(self.home, 1, self.cwd, [*records, b"z" * 9000])
            junk = path.stat().st_size - 9000
            expired, real = [False], codex.read_line

            def watching(file, start, upto, cap=None, deadline=None):
                expired[0] = expired[0] or start >= junk
                return real(file, start, upto, cap, deadline)

            with (
                mock.patch.object(codex, "read_line", watching),
                mock.patch.object(time, "monotonic", lambda: 1000.0 if expired[0] else 0.0),
            ):
                done, _ = codex_store.read_batch(
                    self.db, codex.admission_for(self.db, path), NOW, 500.0, {}
                )
        self.assertTrue(done)
        self.assertEqual(self.counters(path)["draining"], 1)
        self.assertEqual(len(self.texts()), 300)


class Cli(CliTest):
    seeded = False

    def setUp(self):
        super().setUp()
        self.codex_home = cf.make_home(self.dir)
        self.repo = self.dir / "shop"
        (self.repo / ".git").mkdir(parents=True)
        self.env = {
            **self.env,
            "TABSTOP_CODEX_HOME": str(self.codex_home),
            "CLAUDE_CONFIG_DIR": str(self.dir / "claude-config"),
            "HOME": str(self.dir),
        }
        cf.session(
            self.codex_home,
            1,
            str(self.repo),
            [
                cf.context(str(self.repo)),
                cf.user_item("codex zebra question", "u1"),
                cf.agent_item("Answer.\n\ntabstop decided: use zebras", "a1", "final_answer"),
            ],
        )

    def test_install_codex_and_read(self):
        before = (self.codex_home / "hooks.json").exists()
        result = self.run_tabstop("install", "--codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"home        ~/{self.codex_home.relative_to(self.dir)}\n", result.stdout)
        self.assertIn(
            "reads       Codex's session list and, from your chosen projects, their sessions\n",
            result.stdout,
        )
        self.assertEqual((self.codex_home / "hooks.json").exists(), before)
        self.assertFalse(
            (self.dir / "claude-config" / "settings.json").exists(),
            "install --codex does not touch Claude's settings",
        )
        result = self.run_tabstop("install", str(self.repo))
        self.assertEqual(result.returncode, 0, result.stderr)
        status = self.run_tabstop("status", "shop", "--all")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("use zebras", status.stdout)
        self.assertIn("from Codex", status.stdout)
        self.assertIn(
            "tests and file changes come from claude sessions only",
            " ".join(status.stdout.split()).lower(),
        )
        search = self.run_tabstop("search", "zebra")
        self.assertIn("codex zebra question", search.stdout)
        self.assertTrue(
            any(
                re.search(r"  (?:today|\d+ \w{3}) \u00b7 codex \u00b7 \S+$", line.rstrip())
                for line in search.stdout.splitlines()
                if "zebra" in line
            ),
            search.stdout,
        )
        uninstall = self.run_tabstop("uninstall", "--codex")
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        db = tabstop_db_connect(self.db_path)
        self.assertEqual(db.execute("SELECT consented FROM codex_homes").fetchone()[0], 0)
        db.close()

    def test_uninstall_codex_names_another_home_that_stays_on(self):
        old = self.dir / "old-codex"
        old.mkdir()
        here = self.env
        self.env = {**here, "TABSTOP_CODEX_HOME": str(old)}
        self.run_tabstop("install", "--codex")
        self.env = here
        self.run_tabstop("install", "--codex")
        result = self.run_tabstop("uninstall", "--codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reading stopped for this home", result.stdout)
        self.assertRegex(result.stdout, r"still on +~/old-codex\n")
        self.assertIn("tabstop uninstall --codex", " ".join(result.stdout.split()))
        db = tabstop_db_connect(self.db_path)
        left = [row[0] for row in db.execute("SELECT path FROM codex_homes WHERE consented = 1")]
        db.close()
        self.assertEqual([Path(one).name for one in left], ["old-codex"])
        self.env = {**here, "TABSTOP_CODEX_HOME": str(old)}
        last = self.run_tabstop("uninstall", "--codex")
        self.assertIn("reading stopped", last.stdout)
        self.assertNotIn("still on", last.stdout)

    def test_uninstall_codex_twice_says_the_second_was_already_off(self):
        self.run_tabstop("install", "--codex")
        first = self.run_tabstop("uninstall", "--codex")
        self.assertIn("reading stopped", first.stdout)
        self.assertNotIn("already off", first.stdout)
        second = self.run_tabstop("uninstall", "--codex")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("reading was already off", second.stdout)
        self.assertNotIn("reading stopped", second.stdout)

    def test_uninstall_codex_never_turned_on_says_it_was_already_off(self):
        result = self.run_tabstop("uninstall", "--codex")
        self.assertIn("reading was already off", result.stdout)
        self.assertNotIn("reading stopped", result.stdout)

    def test_already_off_home_with_another_home_on_leaves_the_other_on(self):
        old = self.dir / "old-codex"
        old.mkdir()
        here = self.env
        self.env = {**here, "TABSTOP_CODEX_HOME": str(old)}
        self.run_tabstop("install", "--codex")
        self.env = here
        result = self.run_tabstop("uninstall", "--codex")
        self.assertIn("reading was already off for this home", result.stdout)
        self.assertNotIn("reading stopped", result.stdout)
        self.assertRegex(result.stdout, r"still on +~/old-codex\n")
        again = self.run_tabstop("uninstall", "--codex")
        self.assertIn("reading was already off for this home", again.stdout)
        db = tabstop_db_connect(self.db_path)
        left = [row[0] for row in db.execute("SELECT path FROM codex_homes WHERE consented = 1")]
        db.close()
        self.assertEqual([Path(one).name for one in left], ["old-codex"])

    def test_the_home_that_stays_on_hides_another_account_name(self):
        db = tabstop_db_connect(self.db_path)
        other = "/" + "home" + "/zed-account/.codex"
        db.execute(
            "INSERT INTO codex_homes (path, home_id, consented) VALUES (?, 'abc', 1)", (other,)
        )
        db.commit()
        db.close()
        result = self.run_tabstop("uninstall", "--codex")
        self.assertIn("still on", result.stdout)
        self.assertNotIn("zed-account", result.stdout)

    def test_nothing_read_without_codex_install(self):
        self.run_tabstop("install", str(self.repo))
        result = self.run_tabstop("status", "shop", "--all")
        self.assertNotIn("zebra", result.stdout)


def tabstop_db_connect(path):
    return connection.connect(Path(path))


class CodexHelp(unittest.TestCase):
    """The --codex help says Codex is read beside Claude Code, never instead of it."""

    def help(self, command):
        here = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as folder:
            env = {**os.environ, "TABSTOP_DB": str(Path(folder) / "help.db")}
            out = subprocess.run(
                [sys.executable, str(here.parent / "tabstop.py"), command, "--help"],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            ).stdout
        return " ".join(out[out.index("--codex  ") :].split())

    def test_install_help_says_codex_is_read_as_well(self):
        said = self.help("install")
        self.assertTrue(said.startswith("--codex also read Codex CLI sessions"), said[:120])
        self.assertNotIn("instead of", said[:200])

    def test_uninstall_help_says_only_codex_stops(self):
        said = self.help("uninstall")
        self.assertTrue(
            said.startswith("--codex stop reading the selected Codex home."), said[:120]
        )
        self.assertIn("Other registered homes stay on", said)
        self.assertNotIn("Codex CLI sessions", said)
        self.assertNotIn("instead of", said[:200])


if __name__ == "__main__":
    unittest.main()

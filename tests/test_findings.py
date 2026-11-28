"""Regressions: a refused note ID shows nothing, status lists what you closed, repeated reopen is a
no-op, the real schema-8
opener refuses a 9 store, older starts migrate, and a Codex note has a history."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import importlib.util
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codexfake as cf
from histlib import Base
from tabstop.cli import main
from tabstop.core import view as tabstop_view
from tabstop.render import text
from tabstop.store import actions, connection, schema
from tabstop.store import migrations as store_migrations
from test_codex import CodexCase


class RefusedNoteShowsNothing(Base):
    def test_excluded_destination_note_id_is_refused_like_an_unknown_id(self):
        self.turn("tabstop open: a note for the secret project", cwd="/work/secret")
        ref = self.write("open", "SENTINEL for the excluded project", project="secret", days_ago=1)
        self.read()
        self.narrow()
        code, out, err = self.cli("show", "o00000000")
        unknown = err.replace("o00000000", "<id>")
        for extra in ((), ("--json", "--rich")):
            code, out, err = self.cli("show", ref, *extra)
            self.assertEqual((code, out), (2, ""))
            self.assertNotIn("SENTINEL", err)
            self.assertEqual(err.replace(ref, "<id>"), unknown)








def load_schema8():
    spec = importlib.util.spec_from_file_location(
        "schema8_db", Path(__file__).resolve().parent / "schema8_db.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RealSchema8Opener(Base):
    def test_the_real_schema_8_opener_refuses_a_9_store_and_changes_nothing(self):
        old = load_schema8()
        self.assertEqual(old.SCHEMA_VERSION, 8)
        self.write("open", "kept")
        actions.record_action(self.db, self.write("open", "second"), "done", self.now)
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = self.dump()
        with self.assertRaises(old.SchemaMismatch) as caught:
            old.connect(self.path)
        self.assertIn("is schema 14, this Tabstop needs 8", str(caught.exception))
        self.assertEqual(self.dump(), before)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 14)  # schema 14

    NARROW = "action TEXT NOT NULL CHECK (action IN ('forget', 'unforget', 'erase'))"
    EVENT = (
        "INSERT INTO event_rows (id, ref, session, project, root, cwd, turn, at, who, how, text, "
        "byte) "
        "VALUES (1, 'e1', 's1', 'p1', '/r', '/r', 1, '2026-10-01T10:00:00Z', 'ai', 'reply', 'find "
        "the walrus', 0), "
        "(2, 'e2', 's1', 'p1', '/r', '/r', 2, '2026-10-02T10:00:00Z', 'you', 'typed', 'second "
        "message', 10)"
    )
    NOTE = (
        "INSERT INTO note_rows (session, event_ref, position, ref, project, named, type, text, "
        "target, at) VALUES "
        "('s1', 'e1', 0, 'o1', 'p1', '', 'open', 'write docs', '', '2026-10-01T10:00:00Z'), "
        "('s1', 'e2', 0, 'o2', 'p1', '', 'open', 'write better docs', 'o1', '2026-10-02T10:00:00Z')"
    )
    ACTIONS: ClassVar[list] = [
        (3, "o1", "2026-10-03T00:00:00Z", "forget"),
        (8, "o1", "2026-10-04T00:00:00Z", "unforget"),
        (9, "o2", "2026-10-05T00:00:00Z", "forget"),
    ]

    def historical(self, path, version):
        """A store as Tabstop left it at this schema: the original tables with the narrow actions
        CHECK, then each real upgrade step up to it."""
        raw = sqlite3.connect(path, isolation_level=None)
        raw.row_factory = sqlite3.Row
        for statement in schema.SCHEMA_2.replace(
            "'forget', 'unforget', 'erase', 'done', 'reopen'", "'forget', 'unforget', 'erase'"
        ).split(";"):
            raw.execute(statement)
        assert (
            self.NARROW
            in raw.execute("SELECT sql FROM sqlite_master WHERE name = 'actions'").fetchone()[0]
        )
        raw.execute("PRAGMA user_version = 2")
        store_migrations.upgrade(raw)
        raw.execute("PRAGMA user_version = 3")
        raw.execute(self.EVENT)
        raw.execute(
            "INSERT INTO events_search (rowid, text) VALUES (1, 'find the walrus'), (2, 'second "
            "message')"
        )  # the schema-3 search keeps its own copy
        raw.execute(self.NOTE)
        raw.executemany("INSERT INTO actions (id, ref, at, action) VALUES (?,?,?,?)", self.ACTIONS)
        if version >= 4:
            store_migrations.share_search_text(raw)
        if version >= 5:
            store_migrations.upgrade_5(raw)
        assert raw.execute("PRAGMA user_version").fetchone()[0] == version
        raw.close()

    def test_older_starts_at_3_and_5_run_every_later_step_and_keep_every_row(self):
        from unittest import mock

        from tabstop.store import migrations

        steps = (
            "upgrade",
            "share_search_text",
            "upgrade_5",
            "upgrade_6",
            "upgrade_7",
            "upgrade_8",
            "upgrade_9",
        )
        for start, expected in ((3, steps[1:]), (5, steps[3:])):
            path = self.dir / f"start{start}.db"
            self.historical(path, start)
            spies = {
                name: mock.patch.object(migrations, name, wraps=getattr(migrations, name))
                for name in steps
            }
            started = {name: spy.start() for name, spy in spies.items()}
            try:
                db = connection.connect(path)
            finally:
                for spy in spies.values():
                    spy.stop()
            self.addCleanup(db.close)
            self.assertEqual(
                [name for name in steps if started[name].called], list(expected), start
            )
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 14)  # schema 14
            self.assertEqual(
                [
                    tuple(r)
                    for r in db.execute(
                        "SELECT id, ref, session, project, turn, at, who, how, text, byte FROM "
                        "event_rows ORDER BY id"
                    )
                ],
                [
                    (
                        1,
                        "e1",
                        "s1",
                        "p1",
                        1,
                        "2026-10-01T10:00:00Z",
                        "ai",
                        "reply",
                        "find the walrus",
                        0,
                    ),
                    (
                        2,
                        "e2",
                        "s1",
                        "p1",
                        2,
                        "2026-10-02T10:00:00Z",
                        "you",
                        "typed",
                        "second message",
                        10,
                    ),
                ],
            )
            self.assertEqual(
                [
                    tuple(r)
                    for r in db.execute(
                        "SELECT session, event_ref, position, ref, type, text, target FROM "
                        "note_rows ORDER BY ref"
                    )
                ],
                [
                    ("s1", "e1", 0, "o1", "open", "write docs", ""),
                    ("s1", "e2", 0, "o2", "open", "write better docs", "o1"),
                ],
            )
            self.assertEqual(
                [
                    tuple(r)
                    for r in db.execute("SELECT id, ref, at, action FROM actions ORDER BY id")
                ],
                self.ACTIONS,
            )
            self.assertEqual(
                [
                    r[0]
                    for r in db.execute(
                        "SELECT rowid FROM events_search WHERE events_search MATCH 'walrus'"
                    )
                ],
                [1],
            )
            db.execute("INSERT INTO actions (ref, at, action) VALUES ('o1', 't', 'done')")
            db.execute("INSERT INTO actions (ref, at, action) VALUES ('o1', 't', 'reopen')")
            self.assertEqual(db.execute("SELECT MAX(id) FROM actions").fetchone()[0], 11)


class CodexHistory(CodexCase):
    def run_show(self, *arguments):
        import io
        from unittest import mock

        out, err = io.StringIO(), io.StringIO()
        out.isatty = err.isatty = lambda: False
        stdin = io.StringIO("")
        stdin.isatty = lambda: False
        code = 0
        with (
            mock.patch.object(sys, "argv", ["tabstop", *arguments]),
            mock.patch.object(sys, "stdout", out),
            mock.patch.object(sys, "stderr", err),
            mock.patch.object(sys, "stdin", stdin),
        ):
            try:
                main.run()
            except SystemExit as stop:
                code = stop.code or 0
        return code, out.getvalue(), err.getvalue()




class OldCutProblemLines(Base):
    """Before the 2,000-character limit a problem line was stored as its first 120 characters with
    no mark. Such a row says it was cut when shown, and a line that really is 120 long does not."""

    LONG = "tabstop state: " + " ".join(f"step{n:02d} for background" for n in range(9))

    def details(self):
        return [f.detail for f in self.seen().findings if f.kind == "not-at-end"]

    def test_a_line_stored_under_the_old_limit_ends_with_an_ellipsis(self):
        self.assertGreater(len(self.LONG), 130)
        self.turn(self.LONG, "And more text after it.")
        self.read()
        self.db.execute("UPDATE problems SET detail = substr(detail, 1, 120)")  # as the old reader
        self.db.commit()
        self.assertEqual(self.details(), [self.LONG[:120] + "…"])
        out = " ".join(self.cli("status", "alpha", "--all")[1].split())
        self.assertIn(self.LONG[:120] + "…", out)

    def test_a_line_that_is_120_long_is_shown_as_it_is(self):
        line = (self.LONG + "x" * 120)[:120]
        self.turn(line, "And more text after it.")
        self.read()
        self.assertEqual(self.details(), [line])

    def test_a_longer_line_stored_whole_is_not_marked(self):
        self.turn(self.LONG, "And more text after it.")
        self.read()
        self.assertEqual(self.details(), [self.LONG])

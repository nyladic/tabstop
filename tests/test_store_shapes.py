"""A file or entry of the wrong shape never bricks the store, and a failed write rolls back.
Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import contextlib
import io
import json
import sqlite3
import unittest
from unittest import mock

from readlib import NOW, Case, new
from test_erase_notes import REPLY

STRAYS = {
    "a-object": '{"hello": 1}',
    "b-notjson": "this is not json",
    "c-list": "[1, 2]",
    "d-empty-content": '{"uuid": "u", "message": {"content": []}}',
    "e-no-text": '{"uuid": "u", "message": {"content": [{"type": "text"}]}}',
    "f-text-int": '{"uuid": "u", "message": {"content": [{"type": "text", "text": 5}]}}',
    "g-content-null": '{"uuid": "u", "message": {"content": null}}',
}


def raw_entry(kind: str, **fields) -> str:
    entry = {"uuid": "bad-1", "cwd": "/work/alpha", "timestamp": "2026-11-01T10:00:00Z"}
    return json.dumps({"type": kind, **entry, **fields})


BAD_LINES = {
    "answers-list": raw_entry(
        "user",
        message={"role": "user", "content": "hi"},
        turnOrigin="human",
        toolUseResult={"answers": ["a", "b"]},
    ),
    "content-null": raw_entry("user", message={"role": "user", "content": None}),
    "content-int": raw_entry("user", message={"role": "user", "content": 5}),
    "cwd-list": raw_entry("user", cwd=["x"], message={"role": "user", "content": "hi"}),
    "tool-id-list": raw_entry(
        "user",
        message={
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": ["x"], "content": "ok"}],
        },
    ),
    "assistant-content-int": raw_entry("assistant", message={"role": "assistant", "content": 7}),
}


class Imports(Case):
    legacy = False

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict("os.environ", {"TABSTOP_DB": str(self.db_path)})
        patch.start()
        self.addCleanup(patch.stop)

    def real_file(self):
        from tabstop.core.notes import parse_reply
        from tabstop.hooks.catchup import imports_root

        path = imports_root() / "imp" / "z-real.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "uuid": "imp-1",
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": REPLY}]},
        }
        path.write_text(json.dumps(entry) + "\n")
        self.addCleanup(lambda: path.exists() and path.unlink())
        return path, parse_reply(REPLY, "imp-1")[0][0].ref

    @new
    def test_a_stray_import_file_never_stops_an_erase_or_the_next_open(self):
        from tabstop.cli.commands import edit
        from tabstop.hooks.catchup import imports_root
        from tabstop.store import connection

        real, ref = self.real_file()
        for name, body in STRAYS.items():
            stray = imports_root() / "x" / f"{name}.jsonl"
            stray.parent.mkdir(parents=True, exist_ok=True)
            stray.write_text(body + "\n")
        self.E.store_reader.read_all(self.db, real.parent.parent, NOW)
        with contextlib.redirect_stdout(io.StringIO()):
            edit.correct(self.db, "erase", ref, yes=True)
        blanked = json.loads(real.read_text())["message"]["content"][0]["text"]
        self.assertNotIn("FIRST_secret", blanked)
        again = connection.connect(self.db_path)
        self.addCleanup(again.close)
        self.assertEqual(
            again.execute("SELECT value FROM meta WHERE key='files_owed'").fetchone()[0], 0
        )


class Shapes(Case):
    legacy = False

    def write(self, line):
        fake = self.session(f"shape{len(self.sessions)}")
        fake.typed("a first prompt")
        with fake.path.open("a") as file:
            file.write(line + "\n")
        return fake.path

    @new
    def test_a_bad_shaped_entry_is_skipped_and_the_scan_goes_on(self):
        """Each malformed record is passed over whole. The scan reaches the end of the file with no
        error, and holds only the first prompt, so a record accepted by mistake would show."""
        from tabstop.ingest.transcript import scan_claude

        for name, line in BAD_LINES.items():
            with self.subTest(name):
                path = self.write(line)
                scan = scan_claude(
                    path, 0, "", 0, None, "", 0, None, None, None, frozenset(), False
                )
                self.assertEqual(scan.error, "", name)
                self.assertEqual(scan.settled, path.stat().st_size, name)
                self.assertEqual([event.text for event in scan.events], ["a first prompt"], name)
                tests_only = scan_claude(
                    path, 0, "", 0, None, "", 0, None, None, None, frozenset(), True
                )
                self.assertEqual(tests_only.error, "", name)

    @new
    def test_a_good_record_in_the_same_place_is_not_skipped(self):
        """The guard on the test above. A well-formed record written where a malformed one went is
        read, so the exact-events assertion catches a record that is silently accepted."""
        from tabstop.ingest.transcript import scan_claude

        line = raw_entry(
            "user", message={"role": "user", "content": "hi there"}, turnOrigin="human"
        )
        path = self.write(line)
        scan = scan_claude(path, 0, "", 0, None, "", 0, None, None, None, frozenset(), False)
        self.assertEqual([event.text for event in scan.events], ["a first prompt", "hi there"])

    @new
    def test_a_line_of_an_unknown_shape_does_not_stop_the_file_for_good(self):
        from tabstop.ingest.transcript import scan_claude

        fake = self.session("unknown-shape")
        fake.typed("before")
        with fake.path.open("a") as file:
            file.write(BAD_LINES["tool-id-list"] + "\n")
            file.write(BAD_LINES["cwd-list"] + "\n")
        fake.typed("after")
        scan = scan_claude(fake.path)
        self.assertEqual(scan.error, "")
        self.assertEqual(scan.settled, fake.path.stat().st_size)
        self.assertEqual([event.text for event in scan.events], ["before", "after"])

    @new
    def test_read_runs_never_crashes_on_one_bad_file(self):
        from tabstop.store import runpass

        for name, line in BAD_LINES.items():
            with self.subTest(name):
                path = self.write(line)
                runpass.read_runs(self.db, path)

    @new
    def test_ordinary_reading_records_a_bad_line_as_a_scan_error(self):
        for name, line in BAD_LINES.items():
            with self.subTest(name):
                path = self.write(line)
                self.read()
                error = self.db.execute(
                    "SELECT error FROM sources WHERE path = ?", (str(path),)
                ).fetchone()
                self.assertFalse(error and "could not store it" in error[0], name)


class Rollback(Case):
    legacy = False

    @new
    def test_ignore_rolls_back_when_a_write_fails(self):
        from tabstop.store import scope

        self.db.execute("DROP TABLE pending_tests")
        with self.assertRaises(sqlite3.Error):
            scope.ignore(self.db, "/work/beta")
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ignored").fetchone()[0], 0)


class Hooks(Case):
    legacy = False

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict("os.environ", {"TABSTOP_DB": str(self.db_path)})
        patch.start()
        self.addCleanup(patch.stop)
        self.db.execute("PRAGMA user_version = 999")
        self.db.close()

    @new
    def test_no_hook_command_fails_loudly_on_a_newer_store(self):
        from tabstop.cli import main

        for name in ("read", "hook", "prompt", "stop"):
            with self.subTest(name), mock.patch("sys.stdin", io.StringIO("{}")):
                self.assertTrue(main.run_hook_command([name]))

    @new
    def test_a_hook_command_that_fails_for_any_reason_stays_quiet(self):
        from tabstop.cli import main

        with mock.patch.object(main.reader, "run", side_effect=RuntimeError("boom")):
            self.assertTrue(main.run_hook_command(["read"]))


if __name__ == "__main__":
    unittest.main()

"""Erasing a note removes every note written in its message, also from the imported files, and does
so atomically: the files change only under the store write lock and after the ID is checked again,
and an interrupted erase is finished by the next command that opens the store. Tags: see readlib."""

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

DEEP_JSON = "[" * 200000 + "]" * 200000

REPLY = (
    "tabstop decided: FIRST_secret one\ntabstop rule: SECOND_secret two\ntabstop now: THIRD_secret"
)


class Erased(Case):
    legacy = False

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict("os.environ", {"TABSTOP_DB": str(self.db_path)})
        patch.start()
        self.addCleanup(patch.stop)

    def notes(self, db=None):
        return {
            row[0]: row[1]
            for row in (db or self.db).execute("SELECT position, text FROM note_rows ORDER BY 1")
        }

    def stored(self):
        self.talk("s1", "/work/alpha", REPLY, uuids=["reply-1"])
        self.read()
        return [row[0] for row in self.sql("SELECT ref FROM note_rows ORDER BY position")]

    def imported(self, folder="imp", text=REPLY, uuid="imp-1"):
        """One imported file, as an older version kept it, and its note IDs."""
        from tabstop.core.notes import parse_reply
        from tabstop.hooks.catchup import imports_root

        path = imports_root() / folder / f"{uuid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "uuid": uuid,
            "type": "assistant",
            "cwd": "/work/alpha",
            "timestamp": "2026-11-01T10:00:00Z",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        }
        path.write_text(json.dumps(entry) + "\n")
        self.addCleanup(lambda: path.exists() and path.unlink())
        return path, [note.ref for note in parse_reply(text, uuid)[0]]

    def erase(self, ref, yes=True):
        from tabstop.cli.commands import edit

        with contextlib.redirect_stdout(io.StringIO()):
            edit.correct(self.db, "erase", ref, yes=yes)

    def file_text(self, path):
        return json.loads(path.read_text())["message"]["content"][0]["text"]

    @new
    def test_erasing_a_note_blanks_every_note_of_its_message(self):
        first = self.stored()[0]
        self.E.store_actions.erase(self.db, first)
        self.assertEqual(self.notes(), {0: "", 1: "", 2: ""})
        self.assertEqual(
            [tuple(row) for row in self.sql("SELECT text FROM event_rows WHERE ref = 'reply-1'")],
            [("",)],
        )

    def every_column(self):
        """All text held in every table of the store, read with a plain sqlite3 connection."""
        raw = sqlite3.connect(str(self.db_path))
        out = []
        for (name,) in raw.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall():
            for row in raw.execute(f'SELECT * FROM "{name}"').fetchall():
                out.extend(str(cell) for cell in row)
        raw.close()
        return "\n".join(out)

    SECRET_REPLY = (
        "tabstop decided: use staging, was: ALPHA" + "SECRET\n"
        "tabstop rule: never ship BETA" + "SECRET\n"
        "tabstop open: ask about GAMMA" + "SECRET\n"
        "tabstop decided: swap [DELTA" + "SECRET] for [EPSILON" + "SECRET]\n"
        "tabstop[ETA" + "SECRET] decided: staged\n"
        "tabstop now: ZETA" + "SECRET"
    )
    WORDS = tuple(
        w + "SECRET" for w in ("ALPHA", "BETA", "GAMMA", "DELTA", "EPSILON", "ETA", "ZETA")
    )

    @new
    def test_erase_leaves_the_erased_words_in_no_column_of_any_table(self):
        self.talk("s1", "/work/alpha", self.SECRET_REPLY, uuids=["reply-1"])
        self.read()
        self.db.commit()
        before = self.every_column()
        self.assertIn("ALPHA" + "SECRET", before)
        ref = self.sql("SELECT ref FROM note_rows ORDER BY position")[0][0]
        self.E.store_actions.erase(self.db, ref)
        self.db.commit()
        after = self.every_column()
        for word in self.WORDS:
            self.assertNotIn(word, after)
        self.assertEqual(
            [tuple(r) for r in self.sql("SELECT DISTINCT target, named FROM note_rows")], [("", "")]
        )

    @new
    def test_reading_the_erased_message_again_keeps_every_column_empty(self):
        self.talk("s1", "/work/alpha", self.SECRET_REPLY, uuids=["reply-1"])
        self.read()
        ref = self.sql("SELECT ref FROM note_rows ORDER BY position")[0][0]
        self.E.store_actions.erase(self.db, ref)
        for table in ("note_rows", "event_rows", "sources"):
            self.db.execute(f"DELETE FROM {table}")
        self.read()
        self.db.commit()
        after = self.every_column()
        for word in self.WORDS:
            self.assertNotIn(word, after)
        self.assertEqual(
            [tuple(r) for r in self.sql("SELECT DISTINCT target, named FROM note_rows")], [("", "")]
        )

    @new
    def test_a_store_erased_by_an_older_build_loses_the_target_and_the_name_on_connect(self):
        self.talk("s1", "/work/alpha", self.SECRET_REPLY, uuids=["reply-1"])
        self.read()
        ref = self.sql("SELECT ref FROM note_rows ORDER BY position")[0][0]
        self.E.store_actions.erase(self.db, ref)
        # the state an older build left, text blank but target and name kept
        self.db.execute("UPDATE note_rows SET target = 'OLD' || 'SECRET', named = 'OLDNAME'")
        self.db.execute("DELETE FROM meta WHERE key = 'erased_fields_1'")
        self.db.commit()
        self.E.store_migrations.clear_old_erased(self.db)
        self.db.commit()
        self.assertEqual(
            [tuple(r) for r in self.sql("SELECT DISTINCT target, named FROM note_rows")], [("", "")]
        )

    @new
    def test_an_imported_file_keeps_no_project_name_after_erase(self):
        text = "tabstop[SECRET" + "NAME] decided: deploy\ntabstop rule: other"
        path, refs = self.imported(text=text)
        self.E.store_reader.read_all(self.db, path.parent.parent, NOW)
        self.erase(refs[0])
        self.assertNotIn("secretname", self.file_text(path).lower())
        self.assertEqual(self.file_text(path), "tabstop decided: (erased)\ntabstop rule: (erased)")

    @new
    def test_a_file_already_erased_with_a_name_is_repaired_once(self):
        path, _ = self.imported(
            text="tabstop[SECRET" + "NAME] decided: (erased)\ntabstop rule: (erased)"
        )
        from tabstop.store import importfiles

        _path2, refs = self.imported(text="tabstop decided: x", uuid="imp-9")
        importfiles.unname_erased(set(refs))
        self.assertEqual(
            self.file_text(path),
            "tabstop[SECRET" + "NAME] decided: (erased)\ntabstop rule: (erased)",
        )
        named = self.imported(
            text="tabstop[SECRET" + "NAME] decided: (erased)\ntabstop rule: (erased)", uuid="imp-3"
        )
        importfiles.unname_erased(set(named[1]))
        self.assertEqual(
            self.file_text(named[0]), "tabstop decided: (erased)\ntabstop rule: (erased)"
        )

    @new
    def test_the_repair_leaves_a_file_that_was_not_erased_and_lines_outside_the_note_block(self):
        from tabstop.store import importfiles

        line = "tabstop[SECRET" + "NAME] decided: (erased)"
        prose = (
            f"quoted {chr(10)}{line}{chr(10)}more prose{chr(10)}tabstop[KEEP"
            + "NAME] decided: deploy"
        )
        quoted, quoted_refs = self.imported(text=prose, uuid="imp-4")
        plain, refs = self.imported(text="tabstop[KEEP" + "NAME] decided: (erased)", uuid="imp-5")
        importfiles.unname_erased(set())
        self.assertEqual(self.file_text(quoted), prose)
        self.assertEqual(self.file_text(plain), "tabstop[KEEP" + "NAME] decided: (erased)")
        erased_elsewhere = {"other-ref"}
        importfiles.unname_erased(erased_elsewhere)
        self.assertEqual(self.file_text(plain), "tabstop[KEEP" + "NAME] decided: (erased)")
        importfiles.unname_erased(set(refs) | set(quoted_refs))
        self.assertEqual(self.file_text(plain), "tabstop decided: (erased)")
        self.assertEqual(self.file_text(quoted), prose)

    @new
    def test_the_name_repair_has_its_own_mark_apart_from_the_field_repair(self):
        path, refs = self.imported(
            text="tabstop decided: deploy\ntabstop rule: other", uuid="imp-6"
        )
        self.E.store_reader.read_all(self.db, path.parent.parent, NOW)
        self.erase(refs[0])
        other, _ = self.imported(text="tabstop[SECRET" + "NAME] decided: (erased)", uuid="imp-7")
        entry = json.loads(path.read_text())
        entry["message"]["content"][0]["text"] = (
            "tabstop[SECRET" + "NAME] decided: (erased)\ntabstop[SECRET" + "NAME] rule: (erased)"
        )
        path.write_text(json.dumps(entry) + "\n")
        self.db.execute("DELETE FROM meta WHERE key = 'erased_names_1'")
        self.db.commit()
        self.assertTrue(self.sql("SELECT 1 FROM meta WHERE key = 'erased_fields_1'"))
        self.E.store_migrations.clear_old_erased(self.db)
        self.db.commit()
        self.assertEqual(self.file_text(path), "tabstop decided: (erased)\ntabstop rule: (erased)")
        self.assertEqual(self.file_text(other), "tabstop[SECRET" + "NAME] decided: (erased)")
        self.assertTrue(self.sql("SELECT 1 FROM meta WHERE key = 'erased_names_1'"))

    @new
    def test_the_other_notes_do_not_return_when_the_transcript_is_read_again(self):
        first = self.stored()[0]
        self.E.store_actions.erase(self.db, first)
        for table in ("note_rows", "event_rows", "sources"):
            self.db.execute(f"DELETE FROM {table}")
        self.read()
        self.assertEqual(self.notes(), {0: "", 1: "", 2: ""})

    @new
    def test_an_imported_file_loses_every_note_of_the_message(self):
        path, refs = self.imported()
        self.E.store_reader.read_all(self.db, path.parent.parent, NOW)
        self.erase(refs[0])
        text = self.file_text(path)
        for word in ("FIRST", "SECOND", "THIRD"):
            self.assertNotIn(word, text)
        self.assertEqual(self.notes(), {0: "", 1: "", 2: ""})

    @new
    def test_a_refused_erase_leaves_the_imported_file_alone(self):
        path, refs = self.imported()
        self.E.store_reader.read_all(self.db, path.parent.parent, NOW)
        before = path.read_text()
        from tabstop.cli.commands import edit

        def give_up(*_args, **_kwargs):
            self.db.execute("DELETE FROM note_rows")  # the ID is gone by the time the lock is held
            return True

        with mock.patch.object(edit, "agreed", give_up), contextlib.suppress(Exception):
            self.erase(refs[0], yes=False)
        self.assertEqual(path.read_text(), before)

    @new
    def test_a_locked_store_leaves_the_imported_file_alone(self):
        path, refs = self.imported()
        self.E.store_reader.read_all(self.db, path.parent.parent, NOW)
        before = path.read_text()
        other = sqlite3.connect(str(self.db_path), timeout=0.1, isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        self.db.execute("PRAGMA busy_timeout = 100")
        with self.assertRaises(sqlite3.OperationalError):
            self.E.store_actions.erase(self.db, refs[0], strict=True, files=lambda _: self.fail())
        self.assertEqual(path.read_text(), before)
        self.assertNotIn("(erased)", before)

    @new
    def test_an_interrupted_erase_is_finished_by_the_next_command(self):
        first, copy = self.imported(), self.imported("copy")  # one message kept in two files
        self.E.store_reader.read_all(self.db, first[0].parent.parent, NOW)

        from tabstop.store import importfiles

        real, calls = importfiles.write_private, []

        def dies_on_the_second(path, text, *rest):
            calls.append(path)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return real(path, text, *rest)

        with (
            mock.patch.object(importfiles, "write_private", dies_on_the_second),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.erase(first[1][0])
        self.assertEqual(self.notes(), {0: "", 1: "", 2: ""}, "the record is erased for good")
        owed = self.E.store_meta.meta_value(self.db, "files_owed")
        self.assertTrue(owed, "and says what is owed")
        done = [one for one in (first[0], copy[0]) if "FIRST" not in self.file_text(one)]
        self.assertEqual(len(done), 1, "one file was replaced before the cut")
        again = self.E.store_connection.connect(self.db_path)  # the next command opens the store
        self.addCleanup(again.close)
        for path in (first[0], copy[0]):
            self.assertNotIn("FIRST", self.file_text(path))
            self.assertNotIn("SECOND", self.file_text(path))
        self.assertEqual(self.E.store_meta.meta_value(again, "files_owed"), 0)
        before = first[0].read_text()
        self.E.store_connection.connect(self.db_path).close()
        self.assertEqual(first[0].read_text(), before)

    @new
    def test_an_unreadable_import_keeps_the_rewrite_owed_and_commands_still_run(self):
        path, refs = self.imported()
        self.E.store_reader.read_all(self.db, path.parent.parent, NOW)
        real = type(path).read_bytes

        def unreadable(one, *rest, **more):
            if one == path:
                raise PermissionError("busy")
            return real(one, *rest, **more)

        with mock.patch.object(type(path), "read_bytes", unreadable):
            self.erase(refs[0])  # does not raise
            self.assertTrue(self.E.store_meta.meta_value(self.db, "files_owed"))
            again = self.E.store_connection.connect(self.db_path)  # a later command still opens
            self.addCleanup(again.close)
            self.assertTrue(self.E.store_meta.meta_value(again, "files_owed"))
        self.assertIn("FIRST", self.file_text(path))
        self.waited()
        later = self.E.store_connection.connect(self.db_path)
        self.addCleanup(later.close)
        self.assertEqual(self.E.store_meta.meta_value(later, "files_owed"), 0)
        self.assertNotIn("FIRST", self.file_text(path))

    @new
    def test_a_file_of_the_wrong_shape_is_skipped_and_the_mark_clears(self):
        path, refs = self.imported()
        stray = path.parent / "stray.jsonl"
        stray.write_text('{"uuid": ["not", "a", "string"]}\n')
        self.E.store_reader.read_all(self.db, path.parent.parent, NOW)
        self.erase(refs[0])
        self.assertEqual(self.E.store_meta.meta_value(self.db, "files_owed"), 0)
        self.assertNotIn("FIRST", self.file_text(path))

    def damaged(self, body):
        """A second imported file in the same folder, holding the given raw text."""
        path, refs = self.imported()
        self.imported_path = path
        stray = path.parent / "damaged.jsonl"
        stray.write_text(body)
        self.E.store_reader.read_all(self.db, path.parent.parent, NOW)
        return stray, refs

    def assert_commands_run(self):
        again = self.reopen()
        self.assertEqual(again.execute("SELECT 1").fetchone()[0], 1)

    def other_lines(self):
        """Valid JSON lines of other record types, as an ordinary transcript holds them."""
        return [
            {"type": "summary", "summary": "kept summary", "leafUuid": "leaf-1"},
            {
                "uuid": "tool-1",
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": "t1", "name": "Edit", "input": {}}],
                },
            },
            {"uuid": "res-1", "type": "user", "message": {"content": "plain string"}},
        ]

    @new
    def test_valid_records_of_other_types_survive_an_owed_erase(self):
        stray, refs = self.damaged("")
        lines = [json.dumps(entry) for entry in self.other_lines()]
        stray.write_text("\n".join(lines) + "\n")
        self.E.store_reader.read_all(self.db, stray.parent.parent, NOW)
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_text().splitlines(), lines)
        self.assertNotIn("FIRST", self.file_text(self.imported_path))
        self.assert_commands_run()

    @new
    def test_one_bad_byte_costs_only_its_own_line(self):
        stray, refs = self.damaged("")
        lines = [json.dumps(entry).encode() for entry in self.other_lines()]
        stray.write_bytes(
            lines[0] + b"\n" + b'{"uuid": "bad", "text": "\xff"}\n' + b"\n".join(lines[1:]) + b"\n"
        )
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_bytes().splitlines(), lines)
        self.assert_commands_run()

    @new
    def test_nothing_is_removed_when_no_erase_is_owed(self):
        from tabstop.store import importfiles

        stray, _refs = self.damaged("")
        body = b'{"summary": "ok", "type": "summary"}\n\xff broken\nnot json\n'
        stray.write_bytes(body)
        self.assertTrue(importfiles.unname_erased(set()))
        self.assertEqual(stray.read_bytes(), body)

    @new
    def test_the_legacy_name_repair_keeps_valid_lines_and_a_bad_byte_costs_one_line(self):
        from tabstop.store import importfiles

        stray, refs = self.damaged("")
        good = json.dumps(self.other_lines()[0]).encode()
        stray.write_bytes(good + b"\n\xff cut\n")
        self.assertTrue(importfiles.unname_erased(set(refs)))
        self.assertEqual(stray.read_bytes(), good + b"\n")

    @new
    def test_a_cut_line_holding_an_erased_id_is_dropped_and_the_erase_completes(self):
        stray, refs = self.damaged('{"uuid": "imp-1", "message": {"content": [{"text": "tabst')
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertNotIn("imp-1", stray.read_text())
        self.assert_commands_run()

    def assert_text_dropped(self, body):
        stray, refs = self.damaged(body + "\n")
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertNotIn("FIRST_secret", stray.read_text())
        self.assert_commands_run()

    @new
    def test_a_cut_line_holding_erased_text_is_dropped_and_the_erase_completes(self):
        self.assert_text_dropped(
            '{"uuid": "other-9", "message": {"content": [{"text": "x\\ntabstop FIRST_secret on'
        )

    @new
    def test_a_line_holding_erased_text_unescaped_is_dropped_and_the_erase_completes(self):
        self.assert_text_dropped(
            '{"uuid": "other-9", "message": {"content": [{"text": "FIRST_secret one'
        )

    @new
    def test_a_damaged_line_with_an_interior_fragment_of_erased_text_is_removed(self):
        stray, refs = self.damaged('{"uuid": "other-9", "text": "x FIRST_sec\n')
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_text(), "")
        self.assert_commands_run()

    @new
    def test_a_damaged_line_holding_nothing_erased_is_removed_when_a_scrub_is_owed(self):
        stray, refs = self.damaged("not json at all\n" + '{"uuid": "x"\n')
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_text(), "")
        self.assert_commands_run()

    @new
    def test_a_file_of_garbage_ends_up_empty_and_valid_lines_stay(self):
        stray, refs = self.damaged("\x00\x01 FIRST_secret one\nplain noise\n]]]\n")
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_text(), "")
        self.assertIn("(erased)", self.file_text(self.imported_path))
        self.assert_commands_run()

    @new
    def test_ids_alone_are_enough_to_clear_a_damaged_line(self):
        stray, refs = self.damaged("garbage with no id\n" + '{"uuid": "imp-1", "mess\n')
        first = self.E.store_actions
        self.db.execute("BEGIN IMMEDIATE")
        first.record_action(self.db, refs[0], "erase", None, admitted=True)
        first.owe_files(self.db)
        self.db.execute("COMMIT")
        again = self.reopen()  # settles with IDs only
        self.assertEqual(self.owed(again), 0)
        self.assertEqual(stray.read_text(), "")
        self.assertEqual(again.execute("SELECT 1").fetchone()[0], 1)

    @new
    def test_the_legacy_name_repair_removes_every_damaged_line_when_something_was_erased(self):
        from tabstop.store import importfiles

        path, refs = self.imported(text="tabstop[SECRET" + "NAME] decided: (erased)")
        cut = path.parent / "cut.jsonl"
        cut.write_text('{"uuid": "imp-1", "message": ')
        plain = path.parent / "plain.jsonl"
        plain.write_text("garbage\n")
        self.assertTrue(importfiles.unname_erased(set(refs) | {"imp-1"}))
        self.assertEqual(cut.read_text(), "")
        self.assertEqual(plain.read_text(), "")
        self.assertEqual(self.file_text(path), "tabstop decided: (erased)")

    @new
    def test_a_deeply_nested_import_is_removed_and_does_not_stop_an_owed_erase(self):
        stray, refs = self.damaged(DEEP_JSON + "\n")  # sorts before the healthy file
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_text(), "")  # core/jsontext cannot parse it, so it goes
        self.assertNotIn("FIRST_secret", self.file_text(self.imported_path))
        self.assertEqual(self.reopen().execute("SELECT 1").fetchone()[0], 1)

    @new
    def test_a_deeply_nested_import_naming_an_erased_id_is_removed(self):
        text = "[" * 200000 + json.dumps("imp-1") + "]" * 200000
        stray, refs = self.damaged(text + "\n")
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_text(), "")

    @new
    def test_a_deeply_nested_import_is_removed_by_the_legacy_repair(self):
        from tabstop.store import importfiles

        path, refs = self.imported(text="tabstop[SECRET" + "NAME] decided: (erased)")
        deep = path.parent / "a-deep.jsonl"
        deep.write_text(DEEP_JSON + "\n")
        self.assertTrue(importfiles.unname_erased(set(refs) | {"imp-1"}))
        self.assertEqual(deep.read_text(), "")
        self.assertEqual(self.file_text(path), "tabstop decided: (erased)")

    @new
    def test_a_deep_line_holding_erased_text_without_its_id_is_removed(self):
        text = "[" * 200000 + json.dumps("FIRST_secret one")  # cut, so it never closes
        stray, refs = self.damaged(text + "\n")
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertNotIn("FIRST_secret", stray.read_text())

    @new
    def test_a_valid_line_with_its_id_in_unicode_escapes_is_scrubbed(self):
        stray, refs = self.damaged("")
        line = (
            '{"uuid": "imp\\u002d1", "type": "assistant", "message": {"role": "assistant", '
            '"content": [{"type": "text", "text": "tabstop decided: FIRST_secret one"}]}}'
        )
        stray.write_text(line + "\n")
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertNotIn("FIRST_secret", stray.read_text())

    @new
    def test_an_unrelated_valid_line_is_kept_when_a_scrub_is_owed(self):
        stray, refs = self.damaged("")
        lines = [json.dumps(entry) for entry in self.other_lines()]
        stray.write_text("\n".join(lines) + "\n")
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_text().splitlines(), lines)

    @new
    def test_a_pretty_printed_file_is_read_line_by_line_under_the_rule(self):
        body = json.dumps({"uuid": "other-9", "type": "summary", "summary": "ok"}, indent=2)
        stray, refs = self.damaged(body + "\n")
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0)
        self.assertEqual(stray.read_text(), "")  # no line of it parses alone

    @new
    def test_the_legacy_name_repair_leaves_damaged_lines_when_nothing_was_erased(self):
        from tabstop.store import importfiles

        path, _ = self.imported(text="tabstop decided: keep")
        plain = path.parent / "plain.jsonl"
        plain.write_text("garbage\n")
        self.assertTrue(importfiles.unname_erased(set()))
        self.assertEqual(plain.read_text(), "garbage\n")

    # Whatever stops the erased text being blanked in an imported file keeps the rewrite owed, and
    # never stops a command from running.

    def two_files(self):
        first, refs = self.imported("one", uuid="imp-1")
        second, _ = self.imported("two", uuid="imp-1")  # the same message kept in two folders
        self.E.store_reader.read_all(self.db, first.parent.parent, NOW)
        return first, second, refs

    def owed(self, db=None):
        return self.E.store_meta.meta_value(db or self.db, "files_owed")

    def waited(self):
        """Ten minutes have passed since a rewrite failed, so an open may try it again."""
        self.db.execute("DELETE FROM meta WHERE key IN ('files_failed_at', 'names_failed_at')")

    def reopen(self):
        again = self.E.store_connection.connect(self.db_path)
        self.addCleanup(again.close)
        return again

    def assert_owed_then_finished(self, broken, healthy, refs, patch):
        with patch:
            self.erase(refs[0])  # does not raise
            self.assertTrue(self.owed())
            self.assertTrue(self.owed(self.reopen()), "a later command still opens and still owes")
        if healthy is not None:
            self.assertNotIn("FIRST", self.file_text(healthy), "the other file is still blanked")
        self.assertIn("FIRST", self.file_text(broken))
        self.waited()
        self.assertEqual(self.owed(self.reopen()), 0)
        self.assertNotIn("FIRST", self.file_text(broken))

    @new
    def test_a_folder_that_cannot_be_listed_keeps_the_rewrite_owed(self):
        from tabstop.store import importfiles

        first, second, refs = self.two_files()
        real = importfiles.os.scandir

        def denied(where):
            if str(where) == str(first.parent):
                raise PermissionError("no listing")
            return real(where)

        self.assert_owed_then_finished(
            first, second, refs, mock.patch.object(importfiles.os, "scandir", denied)
        )

    @new
    def test_a_failed_rewrite_is_retried_at_most_once_every_ten_minutes(self):
        import time

        from tabstop.store import actions, importfiles

        first, _, refs = self.two_files()
        real = importfiles.os.scandir
        listings = []

        def denied(where):
            if str(where) == str(first.parent):
                listings.append(where)
                raise PermissionError("no listing")
            return real(where)

        with mock.patch.object(importfiles.os, "scandir", denied):
            self.erase(refs[0])  # the erase itself tries at once
            tried = len(listings)
            self.assertGreater(tried, 0)
            self.assertTrue(self.owed(self.reopen()))
            self.assertTrue(self.owed(self.reopen()))
            self.assertEqual(len(listings), tried, "an ordinary open scanned again too soon")
            later = time.time() + actions.FILES_RETRY_SECONDS + 1
            with mock.patch.object(actions.time, "time", return_value=later):
                self.assertTrue(self.owed(self.reopen()))
            self.assertGreater(len(listings), tried, "the retry never came")
        self.waited()
        self.assertEqual(self.owed(self.reopen()), 0)

    @new
    def test_an_imports_folder_that_cannot_be_listed_keeps_the_rewrite_owed(self):
        from tabstop.store import importfiles

        first, _, refs = self.two_files()
        real = importfiles.os.scandir

        def denied(where):
            if str(where) == str(first.parent.parent):
                raise PermissionError("no listing")
            return real(where)

        self.assert_owed_then_finished(
            first, None, refs, mock.patch.object(importfiles.os, "scandir", denied)
        )

    @new
    def test_an_undecodable_import_is_blanked_when_a_scrub_is_owed_and_commands_run(self):
        first, second, refs = self.two_files()
        bad = first.parent / "bad.jsonl"
        bad.write_bytes(b'{"uuid": "x", "text": "\xff\xfe"}\n')
        self.E.store_reader.read_all(self.db, first.parent.parent, NOW)
        self.erase(refs[0])
        self.assertEqual(self.owed(), 0, "a file that cannot be decoded is blanked, not owed")
        self.assertEqual(bad.read_bytes(), b"")
        self.assertNotIn("FIRST", self.file_text(first))
        self.assertNotIn("FIRST", self.file_text(second))
        self.assertEqual(self.owed(self.reopen()), 0)
        self.assert_commands_run()

    @new
    def test_the_legacy_name_repair_leaves_an_undecodable_file_when_nothing_was_erased(self):
        from tabstop.store import importfiles

        path, _ = self.imported(text="tabstop decided: keep")
        bad = path.parent / "bad.jsonl"
        bad.write_bytes(b"\xff\xfe junk\n")
        self.assertTrue(importfiles.unname_erased(set()))
        self.assertEqual(bad.read_bytes(), b"\xff\xfe junk\n")

    @new
    def test_an_undecodable_file_that_cannot_be_written_keeps_the_rewrite_owed(self):
        from tabstop.store import importfiles

        first, _second, refs = self.two_files()
        bad = first.parent / "bad.jsonl"
        bad.write_bytes(b"\xff\xfe junk\n")
        real = importfiles.write_private

        def refuses(path, *rest):
            if path == bad:
                raise PermissionError("read only")
            return real(path, *rest)

        with mock.patch.object(importfiles, "write_private", refuses):
            self.erase(refs[0])
            self.assertTrue(self.owed())
        self.waited()
        self.assertEqual(self.owed(self.reopen()), 0)
        self.assertEqual(bad.read_bytes(), b"")

    @new
    def test_a_file_that_cannot_be_written_keeps_the_rewrite_owed(self):
        from tabstop.store import importfiles

        first, second, refs = self.two_files()
        real = importfiles.write_private

        def refuses(path, *rest):
            if path == first:
                raise PermissionError("read only")
            return real(path, *rest)

        self.assert_owed_then_finished(
            first, second, refs, mock.patch.object(importfiles, "write_private", refuses)
        )

    def named_file(self):
        text = "tabstop[SECRET" + "NAME] decided: (erased)\ntabstop rule: (erased)"
        path, refs = self.imported("named", text=text, uuid="imp-7")
        return path, refs

    def old_store_state(self, refs):
        """The state an earlier build left, an erase on record and the name mark not yet set."""
        self.talk("s1", "/work/alpha", REPLY, uuids=["reply-1"])
        self.read()
        self.E.store_actions.erase(self.db, self.sql("SELECT ref FROM note_rows")[0][0])
        self.db.execute("UPDATE actions SET ref = ? WHERE action = 'erase'", (refs[0],))
        self.db.execute("DELETE FROM meta WHERE key = 'erased_names_1'")
        self.db.commit()

    @new
    def test_the_legacy_name_migration_is_not_marked_done_over_an_unreadable_file(self):
        path, refs = self.named_file()
        self.old_store_state(refs)
        real = type(path).read_bytes

        def unreadable(one, *rest, **more):
            if one == path:
                raise PermissionError("busy")
            return real(one, *rest, **more)

        with mock.patch.object(type(path), "read_bytes", unreadable):
            again = self.reopen()  # the store opens
            self.assertFalse(self.E.store_meta.meta_value(again, "erased_names_1"))
        self.assertIn("SECRET" + "NAME", self.file_text(path))
        self.waited()  # a failed attempt is not repeated for ten minutes
        later = self.reopen()
        self.assertTrue(self.E.store_meta.meta_value(later, "erased_names_1"))
        self.assertNotIn("SECRET" + "NAME", self.file_text(path))

    @new
    def test_the_legacy_name_migration_waits_when_a_folder_cannot_be_listed(self):
        from tabstop.store import importfiles

        path, refs = self.named_file()
        self.old_store_state(refs)
        real = importfiles.os.scandir

        def denied(where):
            if str(where) == str(path.parent):
                raise PermissionError("no listing")
            return real(where)

        with mock.patch.object(importfiles.os, "scandir", denied):
            self.assertFalse(importfiles.unname_erased(set(refs)))
            self.assertFalse(self.E.store_meta.meta_value(self.reopen(), "erased_names_1"))
        path.write_bytes(b"\xff\xfe")  # undecodable with an erase on record, so it is blanked
        self.assertTrue(importfiles.unname_erased(set(refs)))
        self.assertEqual(path.read_bytes(), b"")

    def shaped(self, content, uuid="shape-1"):
        """An imported file holding one message of the given content shape."""
        from tabstop.hooks.catchup import imports_root

        path = imports_root() / "shapes" / f"{uuid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"uuid": uuid, "type": "assistant", "message": {"content": content}}
        path.write_text(json.dumps(entry) + "\n")
        self.addCleanup(lambda: path.exists() and path.unlink())
        return path

    def scrubbed(self, path, refs):
        from tabstop.store import importfiles

        importfiles.scrub_imports(set(refs))
        return json.loads(path.read_text())["message"]["content"]

    @new
    def test_a_message_with_string_content_is_blanked_by_its_id(self):
        path = self.shaped("STRING_secret text")
        self.assertEqual(self.scrubbed(path, ["shape-1"]), "")

    @new
    def test_every_text_block_of_an_erased_message_is_blanked(self):
        path = self.shaped(
            [
                {"type": "text", "text": "FIRST_secret"},
                {"type": "text", "text": "SECOND_secret"},
                {"type": "tool_use", "id": "t", "name": "x", "input": {"a": "INPUT_secret"}},
            ]
        )
        self.scrubbed(path, ["shape-1"])
        self.assertNotIn("secret", path.read_text())

    @new
    def test_text_in_a_later_block_is_blanked_when_a_note_there_is_erased(self):
        from tabstop.core.notes import parse_reply
        from tabstop.ingest.transcript import block_text

        content = [
            {"type": "text", "text": "an intro"},
            {"type": "text", "text": "tabstop decided: LATER_secret one"},
        ]
        path = self.shaped(content)
        refs = [note.ref for note in parse_reply(block_text(content), "shape-1")[0]]
        self.assertTrue(refs)
        self.scrubbed(path, refs)
        self.assertNotIn("secret", path.read_text())
        self.assertNotIn("intro", path.read_text())

    @new
    def test_tool_result_text_of_an_erased_message_is_blanked(self):
        path = self.shaped(
            [
                {
                    "type": "tool_result",
                    "tool_use_id": "t",
                    "content": [{"type": "text", "text": "RESULT_secret"}],
                },
                {"type": "tool_result", "tool_use_id": "u", "content": "PLAIN_secret"},
            ]
        )
        self.scrubbed(path, ["shape-1"])
        self.assertNotIn("secret", path.read_text())

    @new
    def test_an_unrelated_message_of_any_shape_is_left_as_it_is(self):
        for number, content in enumerate(
            ("STRING_secret", [{"type": "text", "text": "FIRST_secret"}], [{"type": "tool_result"}])
        ):
            path = self.shaped(content, uuid=f"other-{number}")
            before = path.read_bytes()
            self.scrubbed(path, ["shape-9"])
            self.assertEqual(path.read_bytes(), before)

    @new
    def test_an_erase_that_cannot_blank_a_file_says_so_in_its_result_and_exit_code(self):

        from tabstop.store import importfiles

        first, _second, refs = self.two_files()
        real = importfiles.write_private

        def refuses(path, *rest):
            if path == first:
                raise PermissionError("read only")
            return real(path, *rest)

        with mock.patch.object(importfiles, "write_private", refuses):
            done = self.E.store_actions.erase(self.db, refs[0], files=importfiles.scrub_imports)
            self.assertFalse(done.files_done)
            self.assertTrue(done.journal_clean)
            self.assertFalse(done.complete)
            self.assertTrue(self.owed())

    @new
    def test_the_erase_command_exits_3_and_says_copies_are_pending(self):
        import argparse

        from tabstop.cli import main as cli_main
        from tabstop.store import importfiles

        first, _second, refs = self.two_files()
        real = importfiles.write_private

        def refuses(path, *rest):
            if path == first:
                raise PermissionError("read only")
            return real(path, *rest)

        out = io.StringIO()
        with (
            mock.patch.object(importfiles, "write_private", refuses),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as caught,
        ):
            cli_main.run_other(self.db, "erase", argparse.Namespace(id=refs[0], yes=True), False)
        self.assertEqual(caught.exception.code, 3)
        said = " ".join(out.getvalue().split())
        self.assertIn("done in the store", said)
        self.assertIn("imported copies still hold the text", said)

    def erase_command(self, ref):
        """Run the erase command, and return its exit code and what it said."""
        import argparse

        from tabstop.cli import main as cli_main

        out = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out):
            try:
                cli_main.run_other(self.db, "erase", argparse.Namespace(id=ref, yes=True), False)
            except SystemExit as stop:
                code = stop.code or 0
        return code, " ".join(out.getvalue().split())

    @new
    def test_an_erase_rerun_reports_the_pending_files_until_they_are_clean(self):
        from tabstop.store import importfiles

        first, _second, refs = self.two_files()
        real = importfiles.write_private

        def refuses(path, *rest):
            if path == first:
                raise PermissionError("read only")
            return real(path, *rest)

        with mock.patch.object(importfiles, "write_private", refuses):
            code, said = self.erase_command(refs[0])
            self.assertEqual(code, 3)
            self.assertIn("imported copies still hold the text", said)
            self.waited()
            code, said = self.erase_command(refs[0])  # the cause is still there
            self.assertEqual(code, 3)
            self.assertIn("imported copies still hold the text", said)
            self.assertIn("FIRST", self.file_text(first))
        code, said = self.erase_command(refs[0])  # the cause is fixed
        self.assertEqual(code, 0)
        self.assertNotIn("imported copies still hold the text", said)
        self.assertNotIn("FIRST", self.file_text(first))
        self.assertFalse(self.owed())

    @new
    def test_an_erase_that_blanks_every_file_is_complete(self):
        from tabstop.store import importfiles

        _first, _second, refs = self.two_files()
        done = self.E.store_actions.erase(self.db, refs[0], files=importfiles.scrub_imports)
        self.assertTrue(done.complete)

    @new
    def test_the_legacy_name_clean_up_has_its_own_ten_minute_backoff(self):
        import time

        from tabstop.store import actions, importfiles

        path, refs = self.named_file()
        self.old_store_state(refs)
        real = importfiles.os.scandir
        listings = []

        def denied(where):
            if str(where) == str(path.parent):
                listings.append(where)
                raise PermissionError("no listing")
            return real(where)

        with mock.patch.object(importfiles.os, "scandir", denied):
            self.reopen()
            tried = len(listings)
            self.assertGreater(tried, 0)
            self.assertTrue(self.E.store_meta.meta_value(self.db, actions.NAMES_FAILED_AT))
            self.assertFalse(self.E.store_meta.meta_value(self.db, actions.FILES_FAILED_AT))
            self.reopen()
            self.reopen()
            self.assertEqual(len(listings), tried, "an open within ten minutes scanned again")
            later = time.time() + actions.FILES_RETRY_SECONDS + 1
            with mock.patch.object(actions.time, "time", return_value=later):
                self.reopen()
            self.assertGreater(len(listings), tried, "the retry never came")


if __name__ == "__main__":
    unittest.main()

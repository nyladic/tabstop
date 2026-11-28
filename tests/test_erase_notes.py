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


if __name__ == "__main__":
    unittest.main()

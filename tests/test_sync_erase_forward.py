"""An erase a bundle brings outlives the bundle: it gates every later write of the message,
it is passed on in this store's own export, it owes the files and the journal their cleanup even
for a note this store never held, and a note's time is read before it is stored."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import os
import shutil
import sqlite3
import tempfile
import time
import unittest

from synckit import note_item
from tabstop.core.notes import note_ref
from tabstop.core.projects import project_id
from tabstop.store import batch, checkpoint, connection, migrations, states
from tabstop.store.errors import SchemaMismatch
from tabstop.sync import importing, items
from tabstop.sync.bundle import Refused
from tabstop.sync.device import Device
from test_sync_import_scope import (
    HERE_ROOT,
    RECEIVED,
    bring,
    column,
    memory_db,
    todo_item,
    tombstone_item,
)

EVENT = "forward-event"
DEVICE = Device("local-device", "laptop", b"\0" * 32, b"\1" * 32, b"\2" * 32)


def exported(db):
    return items.collect(db, project_id(HERE_ROOT), DEVICE).items


class AnErasedMessageGatesEveryLaterRead(unittest.TestCase):
    def test_an_erase_for_a_note_never_held_marks_its_message_for_the_batch_lookups(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        bring(db, [tombstone_item(erased)])
        self.assertIn(EVENT, batch.erased_among(db, [EVENT, "other"]))
        self.assertIn(EVENT, batch.erased_parents(db, [EVENT, "other"]))
        self.assertIn(EVENT, states.erased_refs(db))
        self.assertNotIn("other", batch.erased_among(db, ["other"]))


class AnEraseIsPassedOn(unittest.TestCase):
    def test_a_store_that_never_held_the_note_exports_its_tombstone(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        bring(db, [tombstone_item(erased)])
        found = [one for one in exported(db) if one["kind"] == "tombstone"]
        self.assertEqual(len(found), 1)
        self.assertEqual(
            (found[0]["key"], found[0]["ref"], found[0]["event_ref"], found[0]["position"]),
            (erased["key"], erased["ref"], EVENT, 0),
        )

    def test_a_sibling_held_here_is_exported_as_a_tombstone_not_an_empty_note(self):
        db = memory_db()
        sibling = note_item("sender", EVENT, "state", "Sibling secret", position=1)
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        bring(db, [sibling])
        bring(db, [tombstone_item(erased)])
        out = exported(db)
        self.assertEqual(
            sorted((one["kind"], one["position"]) for one in out if one["kind"] != "action"),
            [("tombstone", 0), ("tombstone", 1)],
        )


class AnImportedEraseOwesItsCleanup(unittest.TestCase):
    def test_a_tombstone_for_an_unknown_note_runs_the_file_cleanup_and_owes_the_journal(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        called = []
        plan = importing.plan_import(db, {"items": [tombstone_item(erased)]}, project_id(HERE_ROOT))
        importing.apply_import(db, plan, HERE_ROOT, RECEIVED, called.append)
        self.assertEqual(len(called), 1)
        self.assertIn(EVENT, called[0])

    def test_an_erase_of_an_already_erased_note_still_owes_the_cleanup(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        bring(db, [tombstone_item(erased)])
        db.execute("DELETE FROM meta WHERE key IN ('files_owed', ?)", (checkpoint.OWED,))
        called = []
        plan = importing.plan_import(db, {"items": [tombstone_item(erased)]}, project_id(HERE_ROOT))
        importing.apply_import(db, plan, HERE_ROOT, RECEIVED, called.append)
        self.assertEqual(len(called), 1)

    def test_the_journal_is_owed_before_the_checkpoint_settles(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        seen = []
        real = checkpoint.settle
        checkpoint.settle = lambda db, wait=0: (
            seen.append(column(db, "SELECT value FROM meta WHERE key = ?", checkpoint.OWED))
            or real(db, wait)
        )
        try:
            bring(db, [tombstone_item(erased)])
        finally:
            checkpoint.settle = real
        self.assertTrue(seen and seen[0] and seen[0][0] >= 1)


class ANotesTimeIsRead(unittest.TestCase):
    def check(self, at):
        item = note_item("sender", EVENT, "decided", "Fine", position=0)
        item["at"] = at
        return importing.check_item(item)

    def test_an_unrepresentable_or_unreadable_time_is_refused(self):
        for at in ("9999-12-31T23:59:59+00:00", "not a time", "", "2026-13-01T00:00:00+00:00"):
            with self.assertRaises(Refused, msg=at):
                self.check(at)

    def test_an_ordinary_time_is_kept_as_given(self):
        self.assertEqual(self.check("2026-12-01T10:00:00+00:00")["at"], "2026-12-01T10:00:00+00:00")


class ABatchGateReadsAnOldShortErase(unittest.TestCase):
    def test_a_wide_ref_is_erased_when_only_its_short_form_was(self):
        db = memory_db()
        wide = note_ref("decided", EVENT, 0)
        db.execute(
            "INSERT INTO actions (ref, at, action) VALUES (?, ?, 'erase')", (wide[:9], RECEIVED)
        )
        self.assertIn(wide, states.erased_refs(db))  # the general gate
        self.assertEqual(batch.erased_among(db, [wide, "other"]), {wide})  # and the batch gate
        self.assertEqual(batch.erased_among(db, ["other"]), set())


class AnOldTimeIsRefused(unittest.TestCase):
    def test_a_time_no_zone_can_show_is_refused_and_the_reader_does_not_raise(self):
        from tabstop.core import clock as shown

        zone = os.environ.get("TZ")
        os.environ["TZ"] = "America/Los_Angeles"
        time.tzset()
        try:
            item = note_item("sender", EVENT, "decided", "Fine", position=0)
            item["at"] = "0001-01-01T00:00:00+00:00"
            with self.assertRaises(Refused):
                importing.check_item(item)
            self.assertEqual(shown.clock("0001-01-01T00:00:00+00:00"), "--:--")
        finally:
            if zone is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = zone
            time.tzset()


class ADuplicateTodoIsOnePlanned(unittest.TestCase):
    def test_two_items_with_one_new_id_are_planned_once_and_the_import_completes(self):
        db = memory_db()
        plan = bring(db, [todo_item("t0000abcd"), todo_item("t0000abcd")])
        self.assertEqual(len(plan.todos_new), 1)
        self.assertEqual(plan.todos_skipped, 1)
        self.assertEqual(column(db, "SELECT id FROM todos"), ["t0000abcd"])


class AStoreAlreadyAtTheSchemaIsChecked(unittest.TestCase):
    def test_connect_refuses_a_schema_17_file_missing_erased_notes(self):
        folder = tempfile.mkdtemp(prefix="ts-shape-", dir="/tmp")
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "t.db")
        connection.connect(path).close()
        raw = sqlite3.connect(path)
        raw.execute("DROP TABLE erased_notes")
        raw.close()
        with self.assertRaises(SchemaMismatch) as caught:
            connection.connect(path)
        self.assertIn("development build", str(caught.exception))
        raw = sqlite3.connect(path)
        self.addCleanup(raw.close)
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("erased_notes", tables)  # refused, not repaired

    def test_the_shape_check_names_erased_notes(self):
        db = ADevelopmentStoreIsRefused().claim(17, ["DROP TABLE erased_notes"])
        with self.assertRaises(SchemaMismatch):
            migrations.refuse_development_shape(db, 17)


class ADevelopmentStoreIsRefused(unittest.TestCase):
    def claim(self, version, statements):
        db = sqlite3.connect(":memory:", isolation_level=None)
        db.row_factory = sqlite3.Row
        migrations.migrate(db)
        for statement in statements:
            db.execute(statement)
        db.execute(f"PRAGMA user_version = {version}")
        return db

    def test_schema_17_without_the_message_column_is_refused(self):
        db = self.claim(
            17,
            [
                "DROP TABLE peer_notes",
                "CREATE TABLE peer_notes (key TEXT PRIMARY KEY, ref TEXT NOT NULL)",
            ],
        )
        with self.assertRaises(SchemaMismatch) as caught:
            migrations.migrate(db)
        self.assertIn("development build", str(caught.exception))

    def test_schema_17_without_erased_messages_is_refused(self):
        db = self.claim(17, ["DROP TABLE erased_messages"])
        with self.assertRaises(SchemaMismatch):
            migrations.migrate(db)

    def test_schema_16_with_an_old_shaped_peer_table_is_refused(self):
        db = self.claim(
            16,
            [
                "DROP TABLE peer_notes",
                "CREATE TABLE peer_notes (key TEXT PRIMARY KEY, ref TEXT NOT NULL)",
            ],
        )
        with self.assertRaises(SchemaMismatch):
            migrations.migrate(db)

    def test_a_leftover_quarantine_table_is_refused(self):
        db = self.claim(17, ["CREATE TABLE peer_quarantine (key TEXT)"])
        with self.assertRaises(SchemaMismatch):
            migrations.migrate(db)

    def test_a_final_shape_store_opens_unchanged(self):
        db = self.claim(17, [])
        self.assertEqual(migrations.migrate(db), 17)


if __name__ == "__main__":
    unittest.main()

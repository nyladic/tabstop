"""An erase a bundle brings outlives the bundle: it gates every later write of the message,
it is passed on in this store's own export, it owes the files and the journal their cleanup even
for a note this store never held, and a note's time is read before it is stored."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import contextlib
import os
import shutil
import sqlite3
import tempfile
import time
import unittest

from synckit import have_cryptography, note_item
from tabstop.core.notes import note_ref
from tabstop.core.projects import project_id
from tabstop.store import actions, batch, checkpoint, connection, migrations, peer, states
from tabstop.store.errors import SchemaMismatch
from tabstop.store.states import action_states as actions_state
from tabstop.sync import importing, items
from tabstop.sync.bundle import Refused
from tabstop.sync.device import Device
from test_sync_import_scope import (
    HERE_ROOT,
    RECEIVED,
    action_item,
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
        importing.apply_import(db, plan, HERE_ROOT, RECEIVED, called.append, via="sender")
        self.assertEqual(len(called), 1)
        self.assertIn(EVENT, called[0])

    def test_an_erase_of_an_already_erased_note_still_owes_the_cleanup(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        bring(db, [tombstone_item(erased)])
        db.execute("DELETE FROM meta WHERE key IN ('files_owed', ?)", (checkpoint.OWED,))
        called = []
        plan = importing.plan_import(db, {"items": [tombstone_item(erased)]}, project_id(HERE_ROOT))
        importing.apply_import(db, plan, HERE_ROOT, RECEIVED, called.append, via="sender")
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
    def test_connect_refuses_a_file_missing_erased_notes(self):
        folder = tempfile.mkdtemp(prefix="ts-shape-")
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


SYNC_TABLES = (
    "peer_notes",
    "peer_todos",
    "erased_messages",
    "erased_notes",
    "project_links",
)


def rebuilt(db, table, mutate):
    """Replace a table by its own definition changed by `mutate`, keeping its indexes."""
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
    indexes = [
        row[0]
        for row in db.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
            "AND sql IS NOT NULL",
            (table,),
        )
    ]
    db.execute(f"DROP TABLE {table}")
    db.execute(mutate(sql))
    for statement in indexes:
        db.execute(statement)


def fresh_17():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    migrations.migrate(db)
    db.execute("PRAGMA user_version = 17")
    return db


class EverySyncTableMustBeInTheFinalShape(unittest.TestCase):
    def refused(self, db, version=17):
        with self.assertRaises(SchemaMismatch) as caught:
            migrations.refuse_development_shape(db, version)
        self.assertIn("development build", str(caught.exception))

    def test_a_store_made_by_this_code_is_accepted_at_16_and_17(self):
        migrations.refuse_development_shape(fresh_17(), 17)
        migrations.refuse_development_shape(fresh_17(), 16)

    def test_a_table_rebuilt_unchanged_is_accepted(self):
        for table in SYNC_TABLES:
            db = fresh_17()
            rebuilt(db, table, lambda sql: sql)
            migrations.refuse_development_shape(db, 17)

    def test_the_erased_notes_table_with_only_a_key_is_refused(self):
        db = fresh_17()
        db.execute("DROP TABLE erased_notes")
        db.execute("CREATE TABLE erased_notes (key TEXT PRIMARY KEY)")
        self.refused(db)

    def test_each_table_changed_in_each_way_is_refused(self):
        changes = {
            "a column's not-null dropped": lambda sql: sql.replace(" NOT NULL", "", 1),
            "the primary key dropped": lambda sql: sql.replace(" PRIMARY KEY", "", 1),
            "a column's type changed": lambda sql: sql.replace("TEXT", "BLOB", 2).replace(
                "INTEGER", "BLOB", 1
            ),
            "a column added": lambda sql: sql[: sql.rindex(")")] + ", extra TEXT)",
            "a default dropped": lambda sql: sql.replace(" DEFAULT ''", "", 1),
            "the check dropped": _without_check,
        }
        for table in SYNC_TABLES:
            for name, change in changes.items():
                db = fresh_17()
                before = db.execute(
                    "SELECT sql FROM sqlite_master WHERE name = ?", (table,)
                ).fetchone()[0]
                if change(before) == before:
                    continue  # this table has nothing of that kind to change
                rebuilt(db, table, change)
                with self.subTest(table=table, change=name):
                    self.refused(db)

    def test_a_missing_column_is_refused_for_each_table(self):
        plain = {  # a column no index holds, so SQLite lets it go
            "peer_notes": "origin_session",
            "peer_todos": "received_at",
            "erased_notes": "origin_session",
        }
        for table, last in plain.items():
            db = fresh_17()
            db.execute(f"ALTER TABLE {table} DROP COLUMN {last}")
            with self.subTest(table=table):
                self.refused(db)

    def test_a_missing_or_extra_index_is_refused(self):
        db = fresh_17()
        db.execute("DROP INDEX peer_notes_ref")
        self.refused(db)
        db = fresh_17()
        db.execute("CREATE INDEX peer_notes_extra ON peer_notes (project)")
        self.refused(db)

    def test_a_schema_16_store_with_a_changed_table_is_refused_too(self):
        db = fresh_17()
        rebuilt(db, "peer_todos", lambda sql: sql.replace(" NOT NULL", "", 1))
        self.refused(db, 16)


def _without_check(sql):
    start = sql.find("CHECK")
    if start < 0:
        return sql
    depth = 0
    for end in range(sql.index("(", start), len(sql)):
        depth += {"(": 1, ")": -1}.get(sql[end], 0)
        if depth == 0:
            break
    return sql[:start] + sql[end + 1 :]


class TheFinalShapesAreWhatTheMigrationsMake(unittest.TestCase):
    def assert_exact(self, db):
        for table, shape in migrations.FINAL_SHAPES.items():
            self.assertEqual(migrations.shape_of(db, table), shape, table)
        self.assertFalse(migrations.has_trigger_on_sync_tables(db))

    def test_a_new_store_matches_them_exactly(self):
        self.assert_exact(fresh_17())

    def test_a_store_migrated_up_from_the_oldest_schema_matches_them_exactly(self):
        import readlib

        folder = tempfile.mkdtemp(prefix="ts-oldest-")
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "t.db")
        readlib.impl(True).store_connection.connect(path).close()
        raw = sqlite3.connect(path)
        self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 9)
        raw.close()
        db = connection.connect(path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 18)
        self.assert_exact(db)

    def test_the_literal_says_what_a_reader_of_it_expects(self):
        # written out here, not read from the code: the table that holds a suggestion's message
        sql, indexes, keys = migrations.FINAL_SHAPES["peer_notes"]
        self.assertTrue(sql.endswith("via_device TEXT NOT NULL DEFAULT '')"))
        self.assertEqual(set(indexes), {"peer_notes_ref", "peer_notes_event"})
        self.assertEqual(keys, ("sqlite_autoindex_peer_notes_1",))


class AnExtraRuleOnAnOtherwiseFinalTableIsRefused(unittest.TestCase):
    def refused(self, db):
        with self.assertRaises(SchemaMismatch):
            migrations.refuse_development_shape(db, 17)

    def test_an_added_check_that_rejects_every_insert(self):
        db = fresh_17()
        rebuilt(db, "peer_notes", lambda sql: sql[:-1] + ", CHECK (0))")
        self.refused(db)

    def test_an_index_made_partial(self):
        db = fresh_17()
        db.execute("DROP INDEX peer_notes_ref")
        db.execute("CREATE INDEX peer_notes_ref ON peer_notes (ref) WHERE state = 'stored'")
        self.refused(db)

    def test_an_index_with_another_collation(self):
        db = fresh_17()
        db.execute("DROP INDEX peer_notes_event")
        db.execute("CREATE INDEX peer_notes_event ON peer_notes (event_ref COLLATE NOCASE)")
        self.refused(db)

    def test_a_column_with_another_collation(self):
        db = fresh_17()
        rebuilt(db, "erased_messages", lambda sql: sql.replace("TEXT", "TEXT COLLATE NOCASE", 1))
        self.refused(db)

    def test_a_trigger_on_a_sync_table(self):
        db = fresh_17()
        db.execute(
            "CREATE TRIGGER no_more BEFORE INSERT ON erased_notes BEGIN "
            "SELECT RAISE(ABORT, 'no'); END"
        )
        self.refused(db)


class AnHlcTheStoreCannotHoldIsRefusedCleanly(unittest.TestCase):
    def tombstone_with(self, hlc):
        item = tombstone_item(note_item("sender", EVENT, "decided", "Fine", position=0))
        item["hlc"] = hlc
        return item

    def test_a_part_of_two_to_the_hundred_is_refused_and_nothing_is_written(self):
        db = memory_db()
        for hlc in ([2**100, 0, "sender"], [1800000000000, 2**100, "sender"]):
            with self.subTest(hlc=hlc), self.assertRaises(Refused):
                importing.check_item(self.tombstone_with(hlc))
            with self.assertRaises(Refused):
                bring(db, [self.tombstone_with(hlc)])
        self.assertEqual(column(db, "SELECT key FROM erased_notes"), [])

    def test_the_edges_of_what_a_column_holds(self):
        for hlc in ([-1, 0, "sender"], [0, -1, "sender"], [2**63, 0, "sender"]):
            with self.subTest(hlc=hlc), self.assertRaises(Refused):
                importing.check_item(self.tombstone_with(hlc))
        for hlc in ([0, 0, "sender"], [2**63 - 1, 2**63 - 1, "sender"]):
            with self.subTest(hlc=hlc):
                importing.check_item(self.tombstone_with(hlc))
                db = memory_db()
                bring(db, [self.tombstone_with(hlc)])
                self.assertEqual(len(column(db, "SELECT key FROM erased_notes")), 1)


class AnExportIsOnlyWrittenIfItCanBeOpened(unittest.TestCase):
    def setUp(self):
        from tabstop.sync import bundle, cipher

        if not have_cryptography():
            self.skipTest("the cryptography package is not installed")
        try:
            cipher.get()
        except cipher.Unavailable:
            self.skipTest("no real age module")
        self.bundle = bundle

    def encode(self, items, checked=False):
        from unittest import mock

        # the size tests use placeholder items; the item check has its own tests below
        keep = mock.patch.object(importing, "check_items", lambda one: one)
        with contextlib.nullcontext() if checked else keep:
            return self.bundle.encode(items, {"remote": "", "name": "n"}, DEVICE, "pass-phrase-x")

    def test_an_item_import_refuses_is_refused_before_any_bytes(self):
        note = note_item("sender", EVENT, "decided", "Fine", position=0)
        good = tombstone_item(note)
        self.assertTrue(self.encode([good], checked=True))
        for name, change in (("an undated action", {"at": ""}), ("a bad key", {"key": "x"})):
            bad = {**action_item(note["ref"], "done"), **change}
            with self.subTest(name), self.assertRaises(self.bundle.Invalid):
                self.encode([good, bad], checked=True)

    def test_export_and_import_refuse_the_same_item_for_the_same_reason(self):
        note = note_item("sender", EVENT, "decided", "Fine", position=0)
        bad = {**action_item(note["ref"], "done"), "at": ""}
        with self.assertRaises(self.bundle.Invalid) as sent:
            self.encode([bad], checked=True)
        with self.assertRaises(self.bundle.Invalid) as received:
            importing.plan_import(memory_db(), {"items": [bad]}, "p0")
        self.assertEqual(sent.exception.args, received.exception.args)
        self.assertIn(note["ref"], sent.exception.label)
        self.assertIn("time", sent.exception.why)
        self.assertEqual(sent.exception.remedy, f"tabstop erase {note['ref']}")

    def test_more_items_than_an_import_reads_are_refused_before_any_bytes(self):
        from unittest import mock

        with mock.patch.object(self.bundle, "MAX_ITEMS", 2):
            with self.assertRaises(self.bundle.TooBig):
                self.encode([{}, {}, {}])
            self.encode([{}, {}])

    def test_a_body_over_the_plaintext_cap_is_refused(self):
        from unittest import mock

        with (
            mock.patch.object(self.bundle, "MAX_BYTES", 600),
            self.assertRaises(self.bundle.TooBig),
        ):
            self.encode([{"text": "x" * 700}])

    def test_a_file_over_the_file_cap_is_refused_though_its_body_fits(self):
        from unittest import mock

        with (
            mock.patch.object(self.bundle, "MAX_FILE_BYTES", 100),
            self.assertRaises(self.bundle.TooBig),
        ):
            self.encode([])

    def test_the_file_cap_leaves_room_for_the_encryption_around_a_full_body(self):
        # age adds under 17 KiB to 64 MiB (a 16-byte tag on each 64 KiB chunk, plus a header)
        room = self.bundle.MAX_FILE_BYTES - self.bundle.MAX_BYTES
        self.assertGreaterEqual(room, 16 * 1024 + 4096)

    def test_the_command_reads_as_many_bytes_as_an_export_may_write(self):
        import inspect

        from tabstop.cli.commands import transfer

        self.assertIn("MAX_FILE_BYTES + 1", inspect.getsource(transfer.decode_file))
        self.assertIn("bundle.TooBig", inspect.getsource(transfer.export))


class AcceptingChecksTheSuggestionAgainInTheWriteTransaction(unittest.TestCase):
    def accept_while(self, between):
        from types import SimpleNamespace
        from unittest import mock

        from tabstop.cli.commands import transfer

        db = memory_db()
        here = project_id(HERE_ROOT)
        rule = note_item("sender", "pending-message", "rule", "Always run the linter", position=0)
        peer.suggest_rule(db, here, rule, RECEIVED, "sender")

        def agreed(*_args, **_kwargs):
            between(db, rule)
            return True

        with (
            mock.patch.object(transfer, "agreed", agreed),
            mock.patch.object(transfer.views, "view", lambda *_a: None),
            mock.patch.object(transfer.views, "visible_roots", lambda *_a: [(here, HERE_ROOT)]),
            mock.patch.object(transfer, "say", lambda *_a, **_k: None),
        ):
            options = SimpleNamespace(id=rule["ref"], yes=False)
            try:
                transfer.accept(db, options)
                ended = None
            except SystemExit as stopped:
                ended = stopped.code
        return db, rule, ended

    def test_a_rule_erased_while_the_question_was_open_is_not_added(self):
        def erase(db, rule):
            actions.record_action(db, rule["ref"], "erase", admitted=True)
            actions.scrub(db, rule["ref"])

        db, _rule, ended = self.accept_while(erase)
        self.assertEqual(ended, 2)
        self.assertEqual(column(db, "SELECT text FROM note_rows WHERE type = 'rule'"), [])
        self.assertEqual(column(db, "SELECT state FROM peer_notes"), ["suggested"])

    def test_a_rule_whose_message_an_erase_scrubbed_is_not_added(self):
        def erase(db, _rule):
            db.execute("INSERT INTO erased_messages (event_ref) VALUES ('pending-message')")

        db, _rule, ended = self.accept_while(erase)
        self.assertEqual(ended, 2)
        self.assertEqual(column(db, "SELECT 1 FROM note_rows WHERE type = 'rule'"), [])

    def test_an_untouched_rule_is_still_accepted(self):
        db, rule, ended = self.accept_while(lambda *_args: None)
        self.assertIsNone(ended)
        self.assertEqual(column(db, "SELECT state FROM peer_notes"), ["accepted"])
        self.assertEqual(
            column(db, "SELECT text FROM note_rows WHERE type = 'rule'"), [rule["text"]]
        )

    def test_an_erase_of_the_source_reaches_the_rule_that_was_accepted(self):
        db, rule, ended = self.accept_while(lambda *_args: None)
        self.assertIsNone(ended)
        self.assertEqual(
            column(db, "SELECT text FROM note_rows WHERE type = 'rule'"), [rule["text"]]
        )
        actions.record_action(db, rule["ref"], "erase", admitted=True)
        actions.scrub(db, rule["ref"])
        self.assertEqual(column(db, "SELECT text FROM note_rows WHERE type = 'rule'"), [""])
        self.assertEqual(
            column(
                db, "SELECT COUNT(*) FROM event_rows WHERE text LIKE ?", "%" + rule["text"] + "%"
            ),
            [0],
        )
        self.assertEqual(column(db, "SELECT text FROM peer_notes"), [""])

    def test_an_erase_leaves_a_rule_that_was_not_accepted_from_it(self):
        db, rule, _ended = self.accept_while(lambda *_args: None)
        db.execute("UPDATE peer_notes SET accepted_ref = ''")  # as if typed by hand
        actions.record_action(db, rule["ref"], "erase", admitted=True)
        actions.scrub(db, rule["ref"])
        self.assertEqual(
            column(db, "SELECT text FROM note_rows WHERE type = 'rule'"), [rule["text"]]
        )

    def test_erasing_the_accepted_rule_blanks_the_suggestion_row_too(self):
        db, rule, _ended = self.accept_while(lambda *_args: None)
        own = column(db, "SELECT accepted_ref FROM peer_notes")[0]
        self.assertEqual(column(db, "SELECT text FROM peer_notes"), [rule["text"]])
        actions.record_action(db, own, "erase", admitted=True)
        actions.scrub(db, own)
        self.assertEqual(column(db, "SELECT text FROM peer_notes"), [""])

    def test_the_erase_question_names_each_rule_it_also_blanks(self):
        from tabstop.cli.commands import edit

        db, rule, _ended = self.accept_while(lambda *_args: None)
        own = column(db, "SELECT accepted_ref FROM peer_notes")[0]
        line = edit.accepted_line(db, rule["ref"])
        self.assertIn("1 rule", line)
        self.assertIn(own[:6], line)
        db.execute("UPDATE peer_notes SET accepted_ref = ''")
        self.assertEqual(edit.accepted_line(db, rule["ref"]), "")

    def test_an_import_erase_that_blanks_an_accepted_rule_says_so_in_the_preview(self):
        from types import SimpleNamespace  # noqa: F401
        from unittest import mock

        from tabstop.cli.commands import transfer
        from test_sync_import_scope import tombstone_item

        db, rule, _ended = self.accept_while(lambda *_args: None)
        here = column(db, "SELECT project FROM peer_notes")[0]
        plan = importing.plan_import(db, {"items": [tombstone_item(rule)]}, here)
        self.assertEqual(len(plan.tombstones), 1)
        said = []
        with mock.patch.object(transfer, "say", said.append):
            transfer.preview(db, plan, {"project": {"name": "n"}}, "n", "/scratch/project-a")
        own = column(db, "SELECT accepted_ref FROM peer_notes")[0]
        line = [one for one in said if one.startswith("It also blanks")]
        self.assertEqual(len(line), 1)
        self.assertIn("1 rule", line[0])
        self.assertIn(own, line[0])


class ASecondYesOnTheSameFile(unittest.TestCase):
    def second_yes(self, items):
        from types import SimpleNamespace
        from unittest import mock

        from tabstop.cli.commands import transfer
        from test_sync_import_scope import HERE_ROOT

        body = {"items": items, "project": {"remote": "", "name": "n"}}
        db = memory_db()
        project = project_id(HERE_ROOT)
        stale = importing.plan_import(db, body, project)  # both runs planned before either wrote
        bring(db, items)  # the first run's write
        said = []
        real = importing.plan_import
        calls = iter([stale, stale])
        with (
            mock.patch.object(transfer, "decode_file", lambda _o: body),
            mock.patch.object(
                transfer,
                "target_project",
                lambda *_a: (project, HERE_ROOT, "n", ("d", "p1a2b3c4d", "")),
            ),
            mock.patch.object(transfer.emit, "ask", lambda _q: "yes"),
            mock.patch.object(transfer, "preview", lambda *_a: None),
            mock.patch.object(transfer, "say", lambda *_a, **_k: None),
            mock.patch.object(transfer, "fail", lambda *a, **_k: said.append(a[0]) or 0),
            mock.patch.object(
                importing, "plan_import", lambda *args: next(calls, None) or real(*args)
            ),
        ):
            transfer.import_(db, SimpleNamespace(project="", file="f"))
        self.assertEqual(
            said, ["Another import wrote some of the same items while you were deciding"]
        )
        return db

    def test_it_ends_with_one_plain_line_and_no_traceback(self):  # the race, not the preview
        db = self.second_yes([todo_item("t0000000a")])
        self.assertEqual(column(db, "SELECT COUNT(*) FROM todos"), [1])

    def test_a_file_with_erases_ends_the_same_way(self):
        from test_sync_import_scope import ghost

        items = [todo_item("t0000000a"), tombstone_item(ghost())]
        db = self.second_yes(items)
        self.assertEqual(column(db, "SELECT COUNT(*) FROM erased_notes"), [1])


class ForwardedNotesFollowARelink(unittest.TestCase):
    """Three devices: the file's device D forwarded a note that device T wrote. After a relink the
    erase still reaches it, because the match is on the device whose file brought it."""

    def test_an_erase_from_the_bringing_device_reaches_a_forwarded_note(self):
        from tabstop.store import peer
        from test_sync_import_scope import HERE_ROOT, OTHER_ROOT, RECEIVED

        note = note_item("third", EVENT, "decided", "Forwarded words", position=0)
        db = memory_db()
        peer.store_notes(db, OTHER_ROOT, [note], RECEIVED, "dev")  # D's file brought T's note
        body = {"device": {"id": "dev"}, "items": [tombstone_item(note, "third")]}
        plan = importing.plan_import(db, body, project_id(HERE_ROOT))  # linked to another one now
        self.assertEqual((len(plan.tombstones), plan.foreign), (1, 0))
        other = {"device": {"id": "stranger"}, "items": [tombstone_item(note, "third")]}
        refused = importing.plan_import(db, other, project_id(HERE_ROOT))
        self.assertEqual((len(refused.tombstones), refused.foreign), (0, 1))


class TiesBreakTheSameOnEveryMachine(unittest.TestCase):
    def state(self, action):
        from tabstop.store.states import ActionState

        return {"r": ActionState(events=[(1, "2026-12-06T00:00:01+00:00", action)])}

    def item(self, action):
        return {"ref": "r", "action": action, "at": "2026-12-06T00:00:01+00:00"}

    def test_two_machines_with_one_millisecond_end_in_the_same_state(self):
        for one, other in (("done", "reopen"), ("forget", "unforget")):
            # machine A holds `one` and receives `other`, machine B the reverse
            a_takes = importing._later(self.item(other), self.state(one))
            b_takes = importing._later(self.item(one), self.state(other))
            self.assertNotEqual(a_takes, b_takes, (one, other))  # exactly one of them moves
            self.assertTrue(b_takes if one in ("done", "forget") else a_takes)

    def test_a_later_time_always_wins_and_the_same_action_never_moves(self):
        later = {**self.item("reopen"), "at": "2026-12-06T00:00:02+00:00"}
        self.assertTrue(importing._later(later, self.state("done")))
        self.assertFalse(importing._later(self.item("done"), self.state("done")))


class OneOrderEverywhere(unittest.TestCase):
    """The shown state, the exported action and the merge test all use states.order_key."""

    T = "2026-12-06T10:00:00.000500+00:00"
    EARLIER = "2026-12-06T09:00:00.000000+00:00"

    def machine(self, *events):
        db = memory_db()
        for at, action in events:
            db.execute(
                "INSERT INTO actions (ref, action, at, seq) VALUES ('r', ?, ?, 1)", (action, at)
            )
        return db

    def shows(self, db):
        return actions_state(db)["r"].person_done

    def sent(self, db):
        from tabstop.sync import items as sync_items

        state = actions_state(db)["r"]
        out = sync_items.Collected()
        device = DEVICE
        found = sync_items._actions(state, "k", {"ref": "r"}, device, {}, out)
        return {one["action"] for one in found if one["action"] in ("done", "reopen")}

    def converge(self, a_events, b_events):
        a, b = self.machine(*a_events), self.machine(*b_events)
        for source, target in ((a, b), (b, a)):
            for action in self.sent(source):
                at = next(e[1] for e in actions_state(source)["r"].events if e[2] == action)
                item = {"ref": "r", "action": action, "at": at}
                if importing._later(item, actions_state(target)):
                    target.execute(
                        "INSERT INTO actions (ref, action, at, seq) VALUES ('r', ?, ?, 1)",
                        (action, at),
                    )
        return self.shows(a), self.shows(b)

    def test_two_actions_in_one_moment_on_one_machine_agree_with_the_other(self):
        # A records done then reopen at the same moment, B holds done
        shown = self.converge([(self.T, "done"), (self.T, "reopen")], [(self.T, "done")])
        self.assertEqual(shown, (True, True))
        self.assertEqual(self.sent(self.machine((self.T, "done"), (self.T, "reopen"))), {"done"})

    def test_a_clock_that_steps_back_cannot_split_two_machines(self):
        shown = self.converge(
            [(self.T, "done"), (self.EARLIER, "reopen")], [(self.EARLIER, "reopen")]
        )
        self.assertEqual(shown, (True, True))


class NothingIsGuessed(unittest.TestCase):
    def test_a_peer_note_with_no_bringing_device_is_refused(self):
        from tabstop.store import peer
        from test_sync_import_scope import HERE_ROOT, RECEIVED

        note = note_item("sender", EVENT, "decided", "Words", position=0)
        with self.assertRaises(ValueError):
            peer.store_notes(memory_db(), HERE_ROOT, [note], RECEIVED, "")

    def test_only_the_exact_duplicate_constraints_are_a_race(self):
        for name in ("todos.id", "peer_notes.key", "peer_todos.id"):
            self.assertIn(f"UNIQUE constraint failed: {name}", importing.DUPLICATES)
        for other in (
            "UNIQUE constraint failed: todos.id_x",
            "UNIQUE constraint failed: todos.id, a.b",
        ):
            self.assertNotIn(other, importing.DUPLICATES)


class TwoFirstImportsOfOneProject(unittest.TestCase):
    """Both read an empty link, then one finishes first. The second must end with nothing written,
    so the link and every note of the file name one project."""

    OTHER = "/scratch/project-b"

    def test_the_second_is_refused_and_writes_nothing(self):
        from test_sync_import_scope import HERE_ROOT, RECEIVED, snapshot, todo_item

        items = [todo_item("t0000000a")]
        db = memory_db()
        first, second = HERE_ROOT, self.OTHER
        plan_one = importing.plan_import(db, {"items": items}, project_id(first))
        plan_two = importing.plan_import(db, {"items": items}, project_id(second))
        link = ("dev", "p1a2b3c4d", "")  # what both saw: no link yet
        importing.apply_import(db, plan_one, first, RECEIVED, None, link)
        before = snapshot(db)
        with self.assertRaises(importing.LinkChanged):
            importing.apply_import(db, plan_two, second, RECEIVED, None, link)
        self.assertEqual(snapshot(db), before)
        self.assertEqual(column(db, "SELECT project FROM project_links"), [project_id(first)])
        self.assertEqual(column(db, "SELECT DISTINCT project FROM todos"), [project_id(first)])

    def test_two_first_imports_into_the_same_project_are_both_fine(self):
        from test_sync_import_scope import HERE_ROOT, RECEIVED, todo_item

        db = memory_db()
        link = ("dev", "p1a2b3c4d", "")
        for ident in ("t0000000a", "t0000000b"):  # neither raises: the target did not change
            plan = importing.plan_import(db, {"items": [todo_item(ident)]}, project_id(HERE_ROOT))
            importing.apply_import(db, plan, HERE_ROOT, RECEIVED, None, link)
        self.assertEqual(column(db, "SELECT COUNT(*) FROM todos"), [2])
        self.assertEqual(column(db, "SELECT COUNT(*) FROM project_links"), [1])

    def test_another_integrity_error_is_not_called_a_race(self):
        from types import SimpleNamespace
        from unittest import mock

        from tabstop.cli.commands import transfer
        from test_sync_import_scope import HERE_ROOT, todo_item

        body = {"items": [todo_item("t0000000a")], "project": {"id": "p1a2b3c4d", "name": "n"}}
        db = memory_db()
        broken = sqlite3.IntegrityError("UNIQUE constraint failed: erased_messages.event_ref")
        with (
            mock.patch.object(transfer, "decode_file", lambda _o: body),
            mock.patch.object(
                transfer,
                "target_project",
                lambda *_a: (project_id(HERE_ROOT), HERE_ROOT, "n", ("d", "p1a2b3c4d", "")),
            ),
            mock.patch.object(transfer.emit, "ask", lambda _q: "yes"),
            mock.patch.object(transfer, "preview", lambda *_a: None),
            mock.patch.object(transfer, "say", lambda *_a, **_k: None),
            mock.patch.object(importing, "apply_import", mock.Mock(side_effect=broken)),
            self.assertRaises(sqlite3.IntegrityError),
        ):
            transfer.import_(db, SimpleNamespace(project="", file="f"))

    def test_the_command_says_so_in_one_line(self):
        from types import SimpleNamespace
        from unittest import mock

        from tabstop.cli.commands import transfer
        from test_sync_import_scope import HERE_ROOT, RECEIVED, todo_item

        items = [todo_item("t0000000a")]
        body = {"items": items, "project": {"id": "p1a2b3c4d", "name": "n"}}
        db = memory_db()
        link = ("dev", "p1a2b3c4d", "")

        def other_run_finishes_first(_question):
            plan = importing.plan_import(db, {"items": items}, project_id(self.OTHER))
            importing.apply_import(db, plan, self.OTHER, RECEIVED, None, link)
            return "yes"

        failures = []
        with (
            mock.patch.object(transfer, "decode_file", lambda _o: body),
            mock.patch.object(
                transfer,
                "target_project",
                lambda *_a: (project_id(HERE_ROOT), HERE_ROOT, "n", link),
            ),
            mock.patch.object(transfer.emit, "ask", other_run_finishes_first),
            mock.patch.object(transfer, "preview", lambda *_a: None),
            mock.patch.object(transfer, "fail", lambda *a, **_k: failures.append(a[0]) or 0),
        ):
            transfer.import_(db, SimpleNamespace(project="", file="f"))
        self.assertEqual(
            failures,
            ["Another import moved this file's link to another project while you were deciding"],
        )
        self.assertEqual(column(db, "SELECT DISTINCT project FROM todos"), [project_id(self.OTHER)])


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
        self.assertEqual(migrations.migrate(db), 18)  # at 17, so only the last step runs


if __name__ == "__main__":
    unittest.main()

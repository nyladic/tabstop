"""An erase reaches the whole message of a note, so what a bundle erases is checked, whatever the
order of its items, against every message it touches: another project's records block it, and a
sibling of the erased note never comes back, even on a first import that holds nothing yet."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import itertools
import unittest

from synckit import note_item
from tabstop.core.projects import project_id
from tabstop.store import migrations, peer
from tabstop.sync.bundle import Refused
from tabstop.sync.importing import check_item
from test_sync_import_scope import (
    HERE_ROOT,
    OTHER_ROOT,
    RECEIVED,
    bring,
    column,
    memory_db,
    tombstone_item,
)

EVENT = "reach-event"


def texts(db):
    return " ".join(
        column(db, "SELECT text FROM note_rows")
        + column(db, "SELECT text FROM event_rows")
        + column(db, "SELECT text FROM peer_notes")
        + column(db, "SELECT text FROM peer_quarantine")
    )


class OtherProjectHoldsTheMessage(unittest.TestCase):
    """Each way another project can hold a record of the message an erase would blank."""

    def holders(self):
        theirs = note_item("elsewhere", EVENT, "rule", "Their rule zebra", position=2)
        other_note = note_item("elsewhere", EVENT, "decided", "Their note zebra", position=3)
        return {
            "suggestion": lambda db: peer.suggest_rule(
                db, project_id(OTHER_ROOT), theirs, RECEIVED
            ),
            "note": lambda db: peer.store_notes(db, OTHER_ROOT, [other_note], RECEIVED),
        }

    def test_an_erase_of_a_note_of_a_shared_message_changes_nothing_in_any_order(self):
        for name, hold in self.holders().items():
            for order in itertools.permutations(range(3)):
                db = memory_db()
                hold(db)
                mine = note_item("sender", EVENT, "decided", "Ours zebra", position=1)
                sibling = note_item("sender", EVENT, "state", "Ours too zebra", position=4)
                peer.store_notes(db, HERE_ROOT, [mine], RECEIVED)  # held before the other arrived
                before = texts(db)
                items = [tombstone_item(mine), mine, sibling]
                plan = bring(db, [items[i] for i in order])
                label = (name, order)
                self.assertIn("Their", texts(db), label)
                self.assertIn("Ours zebra", texts(db), label)
                self.assertEqual(plan.foreign >= 1, True, label)
                self.assertNotIn(
                    "Ours too", texts(db).replace(before, ""), label
                )  # nothing of this bundle written

    def test_a_suggestion_of_another_project_is_not_blanked_by_an_erase_here(self):
        db = memory_db()
        theirs = note_item("elsewhere", EVENT, "rule", "Always run the linter", position=2)
        peer.suggest_rule(db, project_id(OTHER_ROOT), theirs, RECEIVED)
        mine = note_item("sender", EVENT, "decided", "Ours", position=1)
        peer.store_notes(db, HERE_ROOT, [mine], RECEIVED)
        bring(db, [tombstone_item(mine)])
        self.assertEqual(
            column(db, "SELECT text FROM peer_notes WHERE project = ?", project_id(OTHER_ROOT)),
            ["Always run the linter"],
        )
        self.assertEqual(
            column(db, "SELECT text FROM note_rows WHERE ref = ?", mine["ref"]), ["Ours"]
        )


class FirstImport(unittest.TestCase):
    """A bundle that brings the erased note, its tombstone and its siblings to a store that holds
    none of them."""

    def bundle(self):
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        sibling = note_item("sender", EVENT, "state", "Sibling secret", position=1)
        rule = note_item("sender", EVENT, "rule", "Rule secret", position=2)
        return erased, [tombstone_item(erased), erased, sibling, rule]

    def test_no_sibling_of_an_erased_note_is_stored_in_any_item_order(self):
        _, items = self.bundle()
        for order in itertools.permutations(range(4)):
            db = memory_db()
            bring(db, [items[i] for i in order])
            self.assertNotIn("secret", texts(db), order)

    def test_a_sibling_stored_earlier_is_blanked_by_a_tombstone_that_names_its_message(self):
        _, items = self.bundle()
        for order in itertools.permutations(range(4)):
            db = memory_db()
            earlier = note_item("sender", EVENT, "state", "Earlier secret", position=5)
            bring(db, [earlier])
            bring(db, [items[i] for i in order])
            self.assertNotIn("secret", texts(db), order)


class TombstoneNamesItsMessage(unittest.TestCase):
    """The tombstone carries the message and position of the erased note, checked like a note's."""

    def test_a_tombstone_without_its_message_or_position_is_refused(self):
        stone = tombstone_item(note_item("sender", EVENT, "state", "x", position=1))
        check_item(stone)
        for name in ("event_ref", "position"):
            bare = {key: value for key, value in stone.items() if key != name}
            with self.assertRaises(Refused, msg=name):
                check_item(bare)

    def test_a_message_or_position_that_does_not_make_the_ref_is_refused(self):
        stone = tombstone_item(note_item("sender", EVENT, "state", "x", position=1))
        for name, value in (
            ("event_ref", "other"),
            ("position", 2),
            ("event_ref", ""),
            ("position", "1"),
        ):
            with self.assertRaises(Refused, msg=(name, value)):
                check_item({**stone, name: value})

    def test_a_store_that_never_saw_the_erased_note_still_blanks_its_sibling(self):
        db = memory_db()
        bring(db, [note_item("sender", EVENT, "state", "Sibling secret", position=1)])
        erased = note_item("sender", EVENT, "decided", "gone", position=0)
        bring(db, [tombstone_item(erased)])  # the note itself is not in the bundle, nor here
        self.assertNotIn("secret", texts(db))


class ErasedMessageStaysErased(unittest.TestCase):
    """A message an import erased is remembered, so no later bundle brings any of it back."""

    def test_a_sibling_replayed_alone_after_the_first_import_is_skipped(self):
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        sibling = note_item("sender", EVENT, "state", "Sibling secret", position=1)
        rule = note_item("sender", EVENT, "rule", "Rule secret", position=2)
        db = memory_db()
        bring(db, [tombstone_item(erased), erased, sibling, rule])
        for later in (sibling, rule, erased):
            plan = bring(db, [later])
            self.assertEqual(plan.skipped_erased, 1, later["type"])
        self.assertNotIn("secret", texts(db))
        self.assertEqual(
            column(db, "SELECT event_ref FROM erased_messages WHERE event_ref = ?", EVENT), [EVENT]
        )

    def test_every_order_of_every_bundle_leaves_no_text(self):
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        sibling = note_item("sender", EVENT, "state", "Sibling secret", position=1)
        rule = note_item("sender", EVENT, "rule", "Rule secret", position=2)
        pieces = [tombstone_item(erased), erased, sibling, rule]
        for first in itertools.permutations(range(4), 3):
            for second in itertools.permutations(range(4), 2):
                if 0 not in {*first, *second}:
                    continue  # no tombstone in either bundle: nothing is erased
                db = memory_db()
                bring(db, [pieces[i] for i in first])
                bring(db, [pieces[i] for i in second])
                bring(db, pieces[1:])  # the older bundle, replayed whole
                self.assertNotIn("secret", texts(db), (first, second))
            db = memory_db()
            bring(db, pieces[1:])  # the notes first, then the bundle that erases them
            bring(db, [pieces[0]])
            bring(db, pieces[1:])
            self.assertNotIn("secret", texts(db), first)

    def test_a_tombstone_for_a_ref_erased_before_still_records_its_message(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        bring(db, [erased])
        bring(db, [tombstone_item(erased)])
        bring(db, [tombstone_item(erased)])  # nothing new to erase, and no error
        bring(db, [note_item("sender", EVENT, "state", "Sibling secret", position=1)])
        self.assertNotIn("secret", texts(db))


class EveryMessageTextTableIsGated(unittest.TestCase):
    """A table that holds the text of a message must be one `message_erased` guards: a new one
    fails here until it is added to the list and shown to refuse an erased message."""

    TABLES = frozenset({"event_rows", "note_rows", "peer_notes", "peer_quarantine"})

    def test_the_tables_that_hold_message_text_are_exactly_the_gated_ones(self):
        db = memory_db()
        found = set()
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
            names = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if "text" in names and names & {"ref", "event_ref"}:
                found.add(table)
        self.assertEqual(found, self.TABLES)

    def test_each_writer_refuses_an_erased_message(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        bring(db, [tombstone_item(erased)])
        sibling = note_item("sender", EVENT, "state", "Sibling secret", position=1)
        rule = note_item("sender", EVENT, "rule", "Rule secret", position=2)
        peer.store_notes(db, HERE_ROOT, [sibling], RECEIVED)  # called past the plan, on purpose
        peer.suggest_rule(db, project_id(HERE_ROOT), rule, RECEIVED)
        for table in self.TABLES:
            self.assertEqual(
                column(db, f"SELECT COUNT(*) FROM {table} WHERE text LIKE '%secret%'"), [0], table
            )
        self.assertEqual(column(db, "SELECT COUNT(*) FROM peer_notes"), [0])


class LegacySuggestions(unittest.TestCase):
    """Schema 18 gave peer_notes its message. A row made before it gets one or leaves no text."""

    def legacy(self, db):
        db.execute("UPDATE peer_notes SET event_ref = ''")
        db.execute("PRAGMA user_version = 17")
        migrations.upgrade_18(db)

    def test_a_stored_note_recovers_its_message_from_its_own_row(self):
        db = memory_db()
        held = note_item("sender", EVENT, "decided", "Held", position=1)
        bring(db, [held])
        self.legacy(db)
        self.assertEqual(column(db, "SELECT event_ref FROM peer_notes"), [EVENT])

    def test_a_suggestion_with_no_message_to_recover_is_quarantined_not_deleted(self):
        db = memory_db()
        rule = note_item("sender", EVENT, "rule", "Legacy rule zebra", position=2)
        bring(db, [rule])
        self.legacy(db)
        self.assertEqual(column(db, "SELECT COUNT(*) FROM peer_notes"), [0])
        self.assertEqual(column(db, "SELECT text FROM peer_quarantine"), ["Legacy rule zebra"])

    def test_a_quarantined_suggestion_is_not_listed_and_an_erase_of_its_id_blanks_it(self):
        db = memory_db()
        rule = note_item("sender", EVENT, "rule", "Legacy rule zebra", position=2)
        bring(db, [rule])
        self.legacy(db)
        self.assertEqual(
            column(db, "SELECT COUNT(*) FROM peer_notes WHERE state = 'suggested'"), [0]
        )
        bring(db, [tombstone_item(rule)])
        self.assertNotIn("zebra", texts(db))

    def test_a_quarantined_suggestion_is_blanked_when_its_message_is_erased_later(self):
        db = memory_db()
        rule = note_item("sender", EVENT, "rule", "Legacy rule zebra", position=2)
        bring(db, [rule])
        self.legacy(db)
        bring(db, [tombstone_item(note_item("sender", EVENT, "decided", "x")), rule])
        self.assertNotIn("zebra", texts(db))

    def test_an_erase_made_before_the_migration_is_remembered_by_it(self):
        db = memory_db()
        erased = note_item("sender", EVENT, "decided", "Erased secret", position=0)
        bring(db, [erased])
        bring(db, [tombstone_item(erased)])
        db.execute("DELETE FROM erased_messages")
        self.legacy(db)
        bring(db, [note_item("sender", EVENT, "state", "Sibling secret", position=1)])
        self.assertNotIn("secret", texts(db))

    def test_the_quarantined_suggestion_comes_back_with_its_message_on_the_next_bundle(self):
        db = memory_db()
        rule = note_item("sender", EVENT, "rule", "Legacy rule zebra", position=2)
        bring(db, [rule])
        self.legacy(db)
        bring(db, [rule])
        self.assertEqual(column(db, "SELECT event_ref FROM peer_notes"), [EVENT])

    def test_every_peer_note_state_ends_the_migration_with_a_message_or_no_text(self):
        for state in ("stored", "suggested", "accepted"):
            for has_note in (True, False):
                db = memory_db()
                rule = note_item("sender", EVENT, "decided" if has_note else "rule", "T zebra")
                bring(db, [rule])
                db.execute(
                    "UPDATE peer_notes SET state = ?, text = CASE WHEN ? = 'suggested' "
                    "THEN text ELSE '' END",
                    (state, state),
                )
                self.legacy(db)
                for row in db.execute("SELECT event_ref, text FROM peer_notes"):
                    self.assertTrue(row["event_ref"] or not row["text"], (state, has_note))


if __name__ == "__main__":
    unittest.main()

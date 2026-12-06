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
                items = [tombstone_item(mine["ref"]), mine, sibling]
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
        bring(db, [tombstone_item(mine["ref"])])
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
        return erased, [tombstone_item(erased["ref"]), erased, sibling, rule]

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

    def test_a_suggestion_with_no_message_to_recover_leaves_no_text_in_the_store(self):
        db = memory_db()
        rule = note_item("sender", EVENT, "rule", "Legacy rule zebra", position=2)
        bring(db, [rule])
        self.assertIn("zebra", texts(db))
        self.legacy(db)
        self.assertNotIn("zebra", texts(db))
        self.assertEqual(column(db, "SELECT COUNT(*) FROM peer_notes"), [0])

    def test_the_dropped_suggestion_comes_back_with_its_message_on_the_next_bundle(self):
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

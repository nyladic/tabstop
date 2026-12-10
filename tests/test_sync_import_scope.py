"""An import only touches the project it is imported into, adds the new part of a grown bundle,
changes nothing the second time, and leaves nothing behind when it fails."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import itertools
import sqlite3
import unittest
from unittest import mock

from synckit import note_item
from tabstop.core.projects import project_id
from tabstop.store import actions, migrations, peer
from tabstop.sync import importing
from tabstop.sync.bundle import Refused
from tabstop.sync.importing import check_item

HERE_ROOT = "/scratch/project-a"
OTHER_ROOT = "/scratch/project-b"
RECEIVED = "2026-12-06T00:00:00+00:00"
DUMPS = (
    "SELECT * FROM actions ORDER BY rowid",
    "SELECT * FROM note_rows ORDER BY rowid",
    "SELECT * FROM event_rows ORDER BY rowid",
    "SELECT * FROM peer_notes ORDER BY key",
    "SELECT * FROM erased_messages ORDER BY event_ref",
    "SELECT * FROM erased_notes ORDER BY key",
    "SELECT * FROM todos ORDER BY id",
    "SELECT * FROM meta ORDER BY key",
)


def memory_db():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    migrations.migrate(db)
    migrations.ensure_tables(db)
    return db


def origin(device):
    return {"device": device, "tool": "manual", "session": ""}


def action_item(ref, action, device="sender"):
    return {
        "kind": "action",
        "key": "0" * 64,
        "hlc": [1800000000000, 0, device],
        "origin": origin(device),
        "ref": ref,
        "action": action,
        "at": "2026-12-06T00:00:01+00:00",
    }


def tombstone_item(note, device="sender"):
    """The tombstone of a note item: it names the note's message and position, as an export does."""
    return {
        "kind": "tombstone",
        "key": note["key"],
        "hlc": [1800000000000, 0, device],
        "origin": origin(device),
        "ref": note["ref"],
        "event_ref": note["event_ref"],
        "position": note["position"],
    }


def ghost():
    """A note no store holds, to be erased by a tombstone alone."""
    return note_item("sender", "ghost-event", "decided", "")


def todo_item(ident, device="sender"):
    return {
        "kind": "todo",
        "key": "2" * 64,
        "hlc": [1800000000000, 0, device],
        "origin": origin(device),
        "id": ident,
        "text": "Write the release notes",
        "who": "",
        "added_at": "2026-12-06T00:00:00+00:00",
        "touched_at": "2026-12-06T00:00:00+00:00",
        "done_at": None,
    }


def bring(db, items, root=HERE_ROOT):
    plan = importing.plan_import(db, {"items": items}, project_id(root))
    importing.apply_import(db, plan, root, RECEIVED, None, via="sender")
    return plan


def snapshot(db):
    return [[tuple(row) for row in db.execute(sql)] for sql in DUMPS]


def column(db, sql, *args):
    return [row[0] for row in db.execute(sql, args)]


class OtherProject(unittest.TestCase):
    def setUp(self):
        self.db = memory_db()
        self.foreign = note_item("elsewhere", "other-event", "decided", "Keep the nightly backup")
        peer.store_notes(self.db, OTHER_ROOT, [self.foreign], RECEIVED, "sender")
        self.before = snapshot(self.db)

    def text_of_foreign(self):
        return self.db.execute(
            "SELECT text FROM note_rows WHERE ref = ?", (self.foreign["ref"],)
        ).fetchone()["text"]

    def test_an_action_naming_a_foreign_ref_is_counted_and_not_applied(self):
        for name in ("forget", "unforget", "done", "reopen"):
            with self.subTest(action=name):
                plan = bring(self.db, [action_item(self.foreign["ref"], name)])
                self.assertEqual((plan.foreign, plan.actions), (1, []))
        self.assertEqual(snapshot(self.db), self.before)

    def test_an_erase_naming_a_foreign_ref_is_counted_and_not_applied(self):
        plan = bring(self.db, [tombstone_item(self.foreign)])
        self.assertEqual((plan.foreign, plan.tombstones), (1, []))
        self.assertEqual(self.text_of_foreign(), "Keep the nightly backup")
        self.assertEqual(snapshot(self.db), self.before)

    def test_a_note_written_in_a_foreign_message_is_counted_and_not_stored(self):
        again = note_item("sender", "other-event", "state", "Another line", position=1)
        plan = bring(self.db, [again])
        self.assertEqual((plan.foreign, plan.notes), (1, []))
        self.assertEqual(snapshot(self.db), self.before)

    def test_an_erase_of_a_ref_nothing_holds_is_still_kept(self):
        plan = bring(self.db, [tombstone_item(ghost())])
        self.assertEqual((plan.foreign, len(plan.tombstones)), (0, 1))

    def test_a_note_and_its_action_in_the_same_bundle_still_apply(self):
        mine = note_item("sender", "here-event", "decided", "Ship on Monday")
        plan = bring(self.db, [mine, action_item(mine["ref"], "forget")])
        self.assertEqual((plan.foreign, len(plan.notes), len(plan.actions)), (0, 1, 1))
        self.assertEqual(
            [
                r[0]
                for r in self.db.execute("SELECT action FROM actions WHERE ref = ?", (mine["ref"],))
            ],
            ["forget"],
        )

    def test_a_to_do_item_of_another_project_is_left_alone(self):
        peer.store_todo(self.db, project_id(OTHER_ROOT), todo_item("t0000abcd"), RECEIVED)
        before = snapshot(self.db)
        bring(self.db, [todo_item("t0000abcd")])
        self.assertEqual(snapshot(self.db), before)


class TodoTimes(unittest.TestCase):
    """A to-do's times are read as times: one in the far future cannot win every later update."""

    def test_a_far_future_or_unreadable_time_is_refused(self):
        for name in ("added_at", "touched_at", "done_at"):
            for value in ("2999-01-01T00:00:00+00:00", "zzzz", "9"):
                with self.assertRaises(Refused, msg=(name, value)):
                    check_item({**todo_item("t0000abcd"), name: value})

    def test_a_later_update_is_compared_as_a_time_not_as_text(self):
        db = memory_db()
        first = {**todo_item("t0000abcd"), "touched_at": "2026-12-06T10:00:00+00:00"}
        bring(db, [first])
        later = {  # an earlier string, a later instant
            **first,
            "text": "Changed",
            "touched_at": "2026-12-06T09:30:00-02:00",
        }
        bring(db, [later])
        self.assertEqual(column(db, "SELECT text FROM todos"), ["Changed"])
        earlier = {**first, "text": "Stale", "touched_at": "2026-12-06T10:30:00+02:00"}
        bring(db, [earlier])
        self.assertEqual(column(db, "SELECT text FROM todos"), ["Changed"])


class Incremental(unittest.TestCase):
    def setUp(self):
        self.db = memory_db()
        self.first = note_item("sender", "shared-event", "state", "First note", position=0)
        self.second = note_item("sender", "shared-event", "decided", "Second note", position=1)

    def test_a_grown_bundle_adds_only_the_new_note(self):
        bring(self.db, [self.first])
        plan = bring(self.db, [self.first, self.second])
        self.assertEqual((len(plan.notes), plan.already), (1, 1))
        self.assertEqual(
            [
                tuple(r)
                for r in self.db.execute("SELECT position, text FROM note_rows ORDER BY position")
            ],
            [(0, "First note"), (1, "Second note")],
        )
        events = [r["text"] for r in self.db.execute("SELECT text FROM event_rows")]
        self.assertEqual(len(events), 1)
        self.assertIn("First note", events[0])
        self.assertIn("Second note", events[0])
        found = self.db.execute(
            "SELECT rowid FROM events_search WHERE events_search MATCH 'Second'"
        )
        self.assertEqual(len(found.fetchall()), 1)

    def test_the_second_import_of_the_same_bundle_changes_nothing(self):
        bring(self.db, [self.first, self.second, todo_item("t0000abcd")])
        after_first = snapshot(self.db)
        bring(self.db, [self.first, self.second, todo_item("t0000abcd")])
        self.assertEqual(snapshot(self.db), after_first)


class Failure(unittest.TestCase):
    def test_a_failure_part_way_rolls_back_every_write_erases_included(self):
        db = memory_db()
        mine = note_item("elsewhere", "mine-event", "decided", "Never lose the audit log")
        peer.store_notes(db, HERE_ROOT, [mine], RECEIVED, "sender")
        before = snapshot(db)
        new = note_item("sender", "new-event", "state", "A new note")
        items = [
            tombstone_item(mine),
            tombstone_item(ghost()),
            new,
            action_item(new["ref"], "forget"),
            todo_item("t0000abcd"),
        ]
        plan = importing.plan_import(db, {"items": items}, project_id(HERE_ROOT))
        self.assertEqual(len(plan.tombstones), 2)
        with (
            mock.patch.object(peer, "store_todo", side_effect=RuntimeError("cut off")),
            self.assertRaises(RuntimeError),
        ):
            importing.apply_import(db, plan, HERE_ROOT, RECEIVED, None, via="sender")
        self.assertFalse(db.in_transaction)
        self.assertEqual(snapshot(db), before)
        self.assertEqual(
            db.execute("SELECT text FROM note_rows WHERE ref = ?", (mine["ref"],)).fetchone()[
                "text"
            ],
            "Never lose the audit log",
        )

    def test_a_good_import_still_erases_and_owes_nothing_after(self):
        db = memory_db()
        mine = note_item("elsewhere", "mine-event", "decided", "Never lose the audit log")
        peer.store_notes(db, HERE_ROOT, [mine], RECEIVED, "sender")
        bring(db, [tombstone_item(mine)])
        self.assertEqual(
            db.execute("SELECT text FROM note_rows WHERE ref = ?", (mine["ref"],)).fetchone()[
                "text"
            ],
            "",
        )
        self.assertEqual(
            [r[0] for r in db.execute("SELECT action FROM actions WHERE ref = ?", (mine["ref"],))],
            ["erase"],
        )


class BundleOrder(unittest.TestCase):
    """What a bundle erases cannot be written back by the same bundle, in any item order."""

    def everything(self, db):
        """What the bundle left, without the clock and without row numbers."""
        return (
            sorted(tuple(r) for r in db.execute("SELECT ref, project, text FROM note_rows")),
            sorted(
                tuple(r) for r in db.execute("SELECT ref, project, text, state FROM peer_notes")
            ),
            sorted(tuple(r) for r in db.execute("SELECT ref, text FROM event_rows")),
            sorted(tuple(r) for r in db.execute("SELECT ref, action FROM actions")),
        )

    def texts(self, db):
        return " ".join(
            column(db, "SELECT text FROM note_rows")
            + column(db, "SELECT text FROM event_rows")
            + column(db, "SELECT text FROM peer_notes")
        )

    def test_a_sibling_of_an_erased_message_is_not_written_in_any_item_order(self):
        results = set()
        for order in itertools.permutations(range(3)):
            db = memory_db()
            held = note_item("elsewhere", "msg-event", "decided", "First secret line")
            peer.store_notes(db, HERE_ROOT, [held], RECEIVED, "sender")
            sibling = note_item("sender", "msg-event", "state", "Second secret line", position=1)
            rule = note_item("sender", "msg-event", "rule", "Third secret line", position=2)
            items = [tombstone_item(held), sibling, rule]
            bring(db, [items[i] for i in order])
            self.assertNotIn("secret", self.texts(db), order)
            results.add(repr(self.everything(db)))
        self.assertEqual(len(results), 1)

    def test_a_rule_suggestion_of_another_project_survives_in_any_item_order(self):
        results = set()
        for order in itertools.permutations(range(3)):
            db = memory_db()
            theirs = note_item("elsewhere", "shared-event", "rule", "Always run the linter")
            peer.suggest_rule(db, project_id(OTHER_ROOT), theirs, RECEIVED, "sender")
            mine = note_item("sender", "shared-event", "decided", "Ours", position=1)
            bring(db, [mine])  # an earlier import may already hold it
            items = [mine, tombstone_item(mine), tombstone_item(theirs)]
            bring(db, [items[i] for i in order])
            self.assertEqual(
                column(db, "SELECT text FROM peer_notes WHERE project = ?", project_id(OTHER_ROOT)),
                ["Always run the linter"],
                order,
            )
            results.add(repr(self.everything(db)))
        self.assertEqual(len(results), 1)


class AReportOfAnotherProject(unittest.TestCase):
    def test_an_erase_naming_a_message_only_another_projects_report_read_deletes_nothing(self):
        db = memory_db()
        other = project_id(OTHER_ROOT)
        db.execute(
            "INSERT INTO reports (id, project, name, day, start, end, fingerprint, facts, "
            "coverage, model, made_at) VALUES (1, ?, 'n', '2026-12-01', 's', 'e', 'f', '{}', "
            "'{}', 'm', ?)",
            (other, RECEIVED),
        )
        db.execute(
            "INSERT INTO report_deps (report, kind, value, session, turn, event) "
            "VALUES (1, 'event', 'report-only-event', 'sess', 1, 'report-only-event')"
        )
        erased = note_item("sender", "report-only-event", "decided", "x", position=0)
        plan = bring(db, [erased, tombstone_item(erased)])
        self.assertGreaterEqual(plan.foreign, 1)
        self.assertEqual(column(db, "SELECT id FROM reports"), [1])
        self.assertEqual(column(db, "SELECT report FROM report_deps"), [1])


class AReportOfAnotherProjectInASharedTurn(unittest.TestCase):
    def test_an_erase_in_a_turn_another_projects_report_read_keeps_that_report(self):
        db = memory_db()
        here, other = project_id(HERE_ROOT), project_id(OTHER_ROOT)
        for number, owner, message in ((1, here, "message-ours"), (2, other, "message-theirs")):
            db.execute(
                "INSERT INTO reports (id, project, name, day, start, end, fingerprint, facts, "
                "coverage, model, made_at) VALUES (?, ?, 'n', '2026-12-01', 's', 'e', 'f', '{}', "
                "'{}', 'm', ?)",
                (number, owner, RECEIVED),
            )
            db.execute(
                "INSERT INTO report_deps (report, kind, value, session, turn, event) "
                "VALUES (?, 'event', ?, 'shared-session', 3, ?)",
                (number, message, message),
            )
        erased = note_item("sender", "message-ours", "decided", "x", position=0)
        plan = bring(db, [erased, tombstone_item(erased)])
        self.assertGreaterEqual(plan.foreign, 1)
        self.assertEqual(column(db, "SELECT id FROM reports ORDER BY id"), [1, 2])

    def test_an_erase_in_a_turn_only_this_project_read_still_drops_its_report(self):
        db = memory_db()
        db.execute(
            "INSERT INTO reports (id, project, name, day, start, end, fingerprint, facts, "
            "coverage, model, made_at) VALUES (1, ?, 'n', '2026-12-01', 's', 'e', 'f', '{}', "
            "'{}', 'm', ?)",
            (project_id(HERE_ROOT), RECEIVED),
        )
        db.execute(
            "INSERT INTO report_deps (report, kind, value, session, turn, event) "
            "VALUES (1, 'event', 'message-ours', 'shared-session', 3, 'message-ours')"
        )
        erased = note_item("sender", "message-ours", "decided", "x", position=0)
        bring(db, [erased, tombstone_item(erased)])
        self.assertEqual(column(db, "SELECT id FROM reports"), [])


class AChainedReferenceIsFollowedToItsEnd(unittest.TestCase):
    def test_a_message_that_is_also_a_local_suggestions_id_does_not_reach_a_shared_message(self):
        db = memory_db()
        here, other = project_id(HERE_ROOT), project_id(OTHER_ROOT)
        mine = note_item(
            "elsewhere", "chain-shared-message", "rule", "Always run the linter", position=0
        )
        theirs = note_item(
            "elsewhere", "chain-shared-message", "rule", "Never skip review", position=1
        )
        peer.suggest_rule(db, here, mine, RECEIVED, "sender")
        peer.suggest_rule(db, other, theirs, RECEIVED, "sender")
        # the tombstone's message ID is this project's suggestion's own ID, so scrubbing that
        # message goes on to the message the suggestion was written in, which the other project
        # shares
        erased = note_item("sender", mine["ref"], "decided", "x", position=0)
        plan = bring(db, [erased, tombstone_item(erased)])
        self.assertGreaterEqual(plan.foreign, 1)
        self.assertEqual(
            column(db, "SELECT text FROM peer_notes WHERE project = ?", other),
            ["Never skip review"],
        )
        self.assertEqual(column(db, "SELECT event_ref FROM erased_messages"), [])

    def test_the_closure_holds_every_hop_and_scrubbing_any_member_stays_inside_it(self):
        db = memory_db()
        here = project_id(HERE_ROOT)
        first = note_item("elsewhere", "hop-b", "rule", "one", position=0)
        second = note_item("elsewhere", first["ref"], "rule", "two", position=0)
        peer.suggest_rule(db, here, first, RECEIVED, "sender")
        peer.suggest_rule(db, here, second, RECEIVED, "sender")
        reached = actions.scrub_closure(db, {second["ref"]})
        self.assertEqual(reached, {second["ref"], first["ref"], "hop-b"})
        for one in reached:
            self.assertLessEqual(actions.scrub_targets(db, one), reached)


class ACodexSessionThatChangedFolderIsOneErase(unittest.TestCase):
    def codex_row(self, db, ref, root, turn):
        db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES (?, 'codex:home1:ident1', ?, ?, ?, ?, '2026-12-01T00:00:00+00:00', "
            "'you', 'typed', 'run the linter', 14)",
            (ref, project_id(root), root, root, turn),
        )
        db.execute(  # the search index holds the text, as a real read leaves it
            "INSERT INTO events_search (rowid, text) SELECT id, text FROM event_rows WHERE ref = ?",
            (ref,),
        )

    def test_an_erase_of_a_message_does_not_take_the_identical_one_from_another_project(self):
        db = memory_db()
        self.codex_row(db, "codex-here", HERE_ROOT, 1)
        self.codex_row(db, "codex-there", OTHER_ROOT, 2)  # the same session, after a cd
        erased = note_item("sender", "codex-here", "decided", "x", position=0)
        plan = bring(db, [erased, tombstone_item(erased)])
        self.assertGreaterEqual(plan.foreign, 1)
        self.assertEqual(
            column(
                db,
                "SELECT ref FROM event_rows WHERE session LIKE 'codex:%' AND text != '' "
                "ORDER BY ref",
            ),
            ["codex-here", "codex-there"],
        )
        self.assertEqual(column(db, "SELECT event_ref FROM erased_messages"), [])

    def test_the_identical_messages_are_in_what_scrub_works_on(self):
        db = memory_db()
        self.codex_row(db, "codex-here", HERE_ROOT, 1)
        self.codex_row(db, "codex-there", OTHER_ROOT, 2)
        self.assertEqual(actions.scrub_targets(db, "codex-here"), {"codex-here", "codex-there"})

    def test_a_session_of_one_project_still_erases_its_identical_messages(self):
        db = memory_db()
        self.codex_row(db, "codex-one", HERE_ROOT, 1)
        self.codex_row(db, "codex-two", HERE_ROOT, 2)
        erased = note_item("sender", "codex-one", "decided", "x", position=0)
        bring(db, [erased, tombstone_item(erased)])
        self.assertEqual(column(db, "SELECT ref FROM event_rows WHERE text != ''"), [])
        kept = set(column(db, "SELECT event_ref FROM erased_messages"))
        self.assertLessEqual({"codex-one", "codex-two"}, kept)  # both stay erased for a later read


if __name__ == "__main__":
    unittest.main()


class SecondImport(unittest.TestCase):
    def test_a_second_apply_of_one_plan_writes_nothing_and_reports_the_race(self):
        db = memory_db()
        item = note_item("sender", "ev-1", "state", "First note")
        other = note_item("sender", "ev-1", "decided", "Second note", position=1)
        plan = importing.plan_import(db, {"items": [item, other]}, project_id(HERE_ROOT))
        args = (db, plan, HERE_ROOT, RECEIVED, None)
        self.assertTrue(importing.apply_unless_raced(*args, via="sender"))
        before = snapshot(db)
        self.assertFalse(importing.apply_unless_raced(*args, via="sender"))
        self.assertEqual(snapshot(db), before)  # no duplicate line, no second row
        text = db.execute("SELECT text FROM event_rows WHERE ref = 'ev-1'").fetchone()[0]
        self.assertEqual(text.count("First note"), 1)

    def test_a_plan_that_is_not_the_one_shown_is_not_written(self):
        db = memory_db()
        shown = importing.plan_import(
            db, {"items": [note_item("sender", "ev-2", "state", "A")]}, project_id(HERE_ROOT)
        )
        other = importing.plan_import(
            db, {"items": [note_item("sender", "ev-3", "state", "B")]}, project_id(HERE_ROOT)
        )
        before = snapshot(db)
        with self.assertRaises(importing.PlanChanged):
            importing.apply_unless_raced(
                db, other, HERE_ROOT, RECEIVED, None, via="sender", expected=shown
            )
        self.assertEqual(snapshot(db), before)
        self.assertTrue(
            importing.apply_unless_raced(
                db, shown, HERE_ROOT, RECEIVED, None, via="sender", expected=shown
            )
        )


class Strings(unittest.TestCase):
    def refused(self, item):
        with self.assertRaises(Refused):
            check_item(item)

    def test_strings_a_bundle_carries_are_cleaned_or_refused(self):
        good = note_item("sender", "ev-9", "state", "ok")
        cleaned = check_item(
            {
                **good,
                "origin": {
                    **good["origin"],
                    "tool": "x\x1b[31mred",
                    "session": "a" + chr(0x202E) + "b",
                },
            }
        )
        self.assertNotIn("\x1b", cleaned["origin"]["tool"])
        self.assertNotIn(chr(0x202E), cleaned["origin"]["session"])
        self.refused({**good, "text": "a\ud800b"})  # a lone surrogate
        self.refused({**good, "origin": {**good["origin"], "device": "d\udfffx"}})
        self.refused({**good, "target": "not-a-ref"})
        self.refused({**good, "target_key": "zz"})
        self.refused({**good, "hlc": [1, 0, "x" * 5000]})
        self.refused({**todo_item("t0000abcd"), "key": "a\x1bb"})

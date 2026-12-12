"""An import is bound to the project it is imported into, and an erase reaches every table that can
hold text of the erased message, including a rule suggestion and a sibling a later bundle brings."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import unittest

from synckit import note_item
from tabstop.core.projects import project_id
from tabstop.store import actions, peer
from test_sync_import_scope import HERE_ROOT, OTHER_ROOT, RECEIVED, bring, memory_db

EVENT = "shared-event"

# Every table with a text column, and what keeps the text of an erased message out of it. A table
# missing here fails the schema test below: say how its text is erased, or why it holds none.
TEXT_TABLES = {
    "note_attribution": "remove_message deletes the message's rows",
    "note_projects": "remove_message deletes the message's rows",
    "note_turns": "remove_message deletes the message's rows",
    "turn_evidence": "holds IDs and the root of a project that is on, and no text",
    "attribution_turns": "holds IDs only",
    "event_rows": "scrub blanks event_rows.text for the message",
    "events_search": "scrub deletes the message's index entries",
    "note_rows": "scrub blanks text, target and named of every note of the message",
    "peer_notes": "scrub blanks text, target and named of every row of the message",
    "erased_notes": "holds IDs, a time and an origin only: no text",
    "erased_messages": "holds message IDs only: the gate every later write passes",
    "project_links": "holds IDs only: which local project a file's source project is",
    "gate_events": "holds gate results of a change: a sha, a link and a note typed by the owner",
    "problems": "scrub deletes by event_ref",
    "test_runs": "scrub deletes by event_ref",
    "pending_tests": "scrub deletes by event_ref",
    "work": "scrub deletes by event_ref",
    "reports": "drop_reports on every message erased",
    "report_deps": "drop_reports on every message erased",
    "agent_runs": "runs.erase on the message",
    "agent_edits": "runs.erase on the message",
    "agent_commits": "runs.erase on the message",
    "agent_pending": "runs.erase on the message",
    "agent_replay": "holds paths and sizes only",
    "agent_cursors": "holds paths and offsets only",
    "actions": "holds IDs only",
    "todos": "typed to-dos, not message text",
    "peer_todos": "holds IDs and device only",
    "sources": "holds paths only",
    "project_paths": "holds paths only",
    "ignored": "holds paths only",
    "installs": "holds paths only",
    "codex_homes": "holds paths only",
    "codex_erased": "holds fingerprints only",
    "codex_sources": "holds paths only",
    "meta": "holds settings only",
    "scope_skips": "holds paths only",
    "delivered": "holds session names and counters only",
    "folders": "holds paths only",
    "problem_folders": "holds paths only",
    "read_scope": "holds paths only",
    "seq_keep": "holds keys and counters only",
    "source_ranges": "holds paths and digests only",
    "test_cursors": "holds paths and offsets only",
}


def mixed(db, root=HERE_ROOT):
    """A message of one machine with a note, a decision and a rule, imported here."""
    items = [
        note_item("sender", EVENT, "state", "state line zebra", position=0),
        note_item("sender", EVENT, "decided", "decision line zebra", position=1),
        note_item("sender", EVENT, "rule", "rule line zebra", position=2),
    ]
    bring(db, items, root)
    return items


def where_zebra(db):
    """Every table and column that still holds the erased message's text."""
    found = []
    for table in ("event_rows", "note_rows", "peer_notes"):
        for row in db.execute(f"SELECT * FROM {table}"):
            found += [
                (table, value)
                for value in tuple(row)
                if isinstance(value, str) and "zebra" in value
            ]
    if db.execute("SELECT 1 FROM events_search WHERE events_search MATCH 'zebra'").fetchone():
        found.append(("events_search", "text"))
    return found


class SchemaCoverage(unittest.TestCase):
    def test_every_table_with_a_text_column_is_accounted_for_by_the_erase(self):
        db = memory_db()
        seen = set()
        for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
            name = row["name"]
            if name.startswith(("sqlite_", "events_search_")):
                continue
            columns = db.execute(f"PRAGMA table_info({name})").fetchall()
            if any("TEXT" in (col["type"] or "").upper() for col in columns) or name == (
                "events_search"
            ):
                seen.add(name)
        self.assertEqual(sorted(seen - set(TEXT_TABLES)), [], "a table the erase does not cover")


class ErasePerTable(unittest.TestCase):
    def setUp(self):
        self.db = memory_db()
        self.items = mixed(self.db)
        self.assertTrue(where_zebra(self.db))

    def erase(self, which):
        # the way an import erases: not strict, so a suggestion's ID is accepted too
        actions.erase_within(self.db, self.items[which]["ref"], None, False)

    def test_erasing_the_regular_note_blanks_the_suggestion_from_the_same_message(self):
        self.erase(0)
        self.assertEqual(where_zebra(self.db), [])
        text = self.db.execute("SELECT text FROM peer_notes WHERE state = 'suggested'").fetchone()
        self.assertEqual(text["text"], "")

    def test_erasing_the_suggestion_blanks_the_notes_of_the_same_message(self):
        self.erase(2)
        self.assertEqual(where_zebra(self.db), [])

    def test_event_rows_text_is_blank_after_an_erase(self):
        self.erase(1)
        texts = [r["text"] for r in self.db.execute("SELECT text FROM event_rows")]
        self.assertEqual(texts, [""])

    def test_note_rows_text_is_blank_after_an_erase(self):
        self.erase(1)
        rows = self.db.execute("SELECT text, target, named FROM note_rows").fetchall()
        self.assertTrue(rows)
        self.assertEqual({tuple(r) for r in rows}, {("", "", "")})

    def test_peer_notes_text_is_blank_after_an_erase(self):
        self.erase(1)
        rows = self.db.execute("SELECT text, target, named FROM peer_notes").fetchall()
        self.assertEqual({tuple(r) for r in rows}, {("", "", "")})

    def test_events_search_holds_nothing_of_the_message_after_an_erase(self):
        self.erase(1)
        found = self.db.execute("SELECT 1 FROM events_search WHERE events_search MATCH 'zebra'")
        self.assertIsNone(found.fetchone())


class StaleBundle(unittest.TestCase):
    def setUp(self):
        self.db = memory_db()
        self.items = mixed(self.db)
        actions.erase_within(self.db, self.items[0]["ref"], None, False)

    def test_a_sibling_never_seen_before_does_not_come_back_into_an_erased_message(self):
        newer = note_item("sender", EVENT, "open", "new sibling zebra", position=3)
        plan = bring(self.db, [*self.items, newer])
        self.assertEqual((plan.notes, plan.skipped_erased > 0), ([], True))
        self.assertEqual(where_zebra(self.db), [])

    def test_a_new_rule_of_an_erased_message_is_not_suggested(self):
        newer = note_item("sender", EVENT, "rule", "late rule zebra", position=4)
        plan = bring(self.db, [newer])
        self.assertEqual(plan.rules, [])
        self.assertEqual(where_zebra(self.db), [])

    def test_the_same_holds_after_the_message_was_erased_by_its_own_ID(self):
        db = memory_db()
        items = mixed(db)
        actions.erase_within(db, EVENT, None, False)
        bring(db, [note_item("sender", EVENT, "open", "more zebra", position=5), *items])
        self.assertEqual(where_zebra(db), [])


class BoundToProject(unittest.TestCase):
    def test_a_note_naming_another_project_is_stored_in_the_import_target(self):
        db = memory_db()
        victim = note_item("local", "victim-event", "decided", "Keep the backup")
        peer.store_notes(db, OTHER_ROOT, [victim], RECEIVED, "sender")
        crafted = note_item(
            "sender", "crafted-event", "decided", "Drop the backup", target=victim["ref"]
        )
        crafted["named"] = "project-b"
        bring(db, [crafted], HERE_ROOT)
        row = db.execute(
            "SELECT project, named FROM note_rows WHERE ref = ?", (crafted["ref"],)
        ).fetchone()
        self.assertEqual((row["project"], row["named"]), (project_id(HERE_ROOT), ""))

    def test_accepting_a_suggestion_marks_only_the_row_of_its_own_project(self):
        db = memory_db()
        item = note_item("sender", EVENT, "rule", "rule line", position=0)
        bring(db, [item], HERE_ROOT)
        peer.mark_accepted(db, item["ref"], project_id(OTHER_ROOT), "own-ref")
        self.assertEqual(db.execute("SELECT state FROM peer_notes").fetchone()[0], "suggested")


if __name__ == "__main__":
    unittest.main()

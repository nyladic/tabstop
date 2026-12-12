"""Schema 18 preserves existing note identities and their effective destinations."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tabstop.core.notes import parse_reply
from tabstop.store import actions, ingest, migrations
from tabstop.store.connection import connect
from tabstop.store.schema import SCHEMA_VERSION

# T06-06-C01 specifies legacy routing using the old authorized filing rules.
CASES = (
    ("known-name", "beta", "beta-id"),
    ("known-id", "beta-id", "beta-id"),
    ("unknown-name", "missing", None),
    ("excluded-name", "private", None),
)


class Schema18(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="schema18-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        env = mock.patch.dict("os.environ", {"TABSTOP_DB": str(self.root / "store.db")})
        env.start()
        self.addCleanup(env.stop)
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        with (
            mock.patch.object(migrations, "upgrade_18", lambda _db: None),
            mock.patch.object(migrations, "upgrade_19", lambda _db: None),
        ):
            migrations.run_steps(self.db, 0)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 17)
        self.db.execute(
            "INSERT INTO note_rows (session, event_ref, position, ref, project, named, type, "
            "text, target, at) VALUES ('s', 'e', 0, 'n1', 'alpha', '', 'state', "
            "'Checks pass', '', '2026-01-01')"
        )

    def upgrade(self):
        self.db.execute("BEGIN")
        migrations.upgrade_18(self.db)
        self.db.execute("COMMIT")

    def register(self, name, project):
        path = self.root / name
        path.mkdir(parents=True)
        self.db.execute("INSERT INTO project_paths VALUES (?, ?)", (str(path), project))
        self.db.execute("INSERT INTO read_scope VALUES (?, '')", (str(path),))
        return path

    def associations(self):
        return [
            tuple(row)
            for row in self.db.execute(
                "SELECT session, event_ref, position, project, provenance "
                "FROM note_projects ORDER BY session, event_ref, position, project"
            )
        ]

    def test_upgrade_preserves_note_and_associates_legacy_project(self):
        before = tuple(self.db.execute("SELECT * FROM note_rows").fetchone())
        self.db.execute("BEGIN")
        migrations.upgrade_18(self.db)
        self.db.execute("COMMIT")
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 18)
        self.assertEqual(tuple(self.db.execute("SELECT * FROM note_rows").fetchone()), before)
        self.assertEqual(
            tuple(self.db.execute("SELECT state, cross_project FROM note_attribution").fetchone()),
            ("legacy", 0),
        )
        self.assertEqual(
            tuple(self.db.execute("SELECT project, provenance FROM note_projects").fetchone()),
            ("alpha", "legacy"),
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM note_turns").fetchone()[0], 0)

    def test_upgrade_rolls_back_on_failure(self):
        self.db.execute("BEGIN")
        with (
            mock.patch.object(migrations, "legacy_attributions", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            migrations.upgrade_18(self.db)
        self.db.execute("ROLLBACK")
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 17)
        self.assertIsNone(
            self.db.execute(
                "SELECT name FROM sqlite_master WHERE name = 'note_attribution'"
            ).fetchone()
        )

    def test_upgrade_creates_exact_relation_columns(self):
        self.db.execute("BEGIN")
        migrations.upgrade_18(self.db)
        self.db.execute("COMMIT")
        expected = {
            "note_attribution": ["session", "event_ref", "position", "state", "cross_project"],
            "note_projects": ["session", "event_ref", "position", "project", "provenance"],
            "note_turns": ["session", "event_ref", "position", "turn"],
            "turn_evidence": [
                "session",
                "turn",
                "evidence_key",
                "kind",
                "project",
                "worktree_root",
            ],
            "attribution_turns": ["session", "turn", "start_project", "state"],
        }
        for table, columns in expected.items():
            with self.subTest(table=table):
                self.assertEqual(
                    [row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")],
                    columns,
                )

    def test_erased_note_has_no_attribution(self):
        self.db.execute("UPDATE note_rows SET text = '' WHERE ref = 'n1'")
        self.db.execute("INSERT INTO actions (ref, at, action) VALUES ('n1', '', 'erase')")
        self.db.execute("BEGIN")
        migrations.upgrade_18(self.db)
        self.db.execute("COMMIT")
        self.assertEqual(self.db.execute("SELECT count(*) FROM note_attribution").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT text FROM note_rows").fetchone()[0], "")

    def test_old_named_resolution_has_no_unresolved_fallback(self):
        self.register("alpha", "alpha")
        self.register("beta", "beta-id")
        private = self.register("private", "private-id")
        self.db.execute("INSERT INTO ignored VALUES (?, '')", (str(private),))
        for index, (case, named, _) in enumerate(CASES, 1):
            self.db.execute(
                "INSERT INTO note_rows (session, event_ref, position, ref, project, named, "
                "type, text, target, at) VALUES ('s', ?, ?, 'n1', 'alpha', ?, 'state', "
                "'Checks pass', '', '2026-01-01')",
                (case, index, named),
            )
        self.upgrade()
        for index, (case, _, destination) in enumerate(CASES, 1):
            with self.subTest(case=case):
                self.assertEqual(
                    [
                        tuple(row)
                        for row in self.db.execute(
                            "SELECT project, provenance FROM note_projects WHERE event_ref = ?",
                            (case,),
                        )
                    ],
                    [(destination, "legacy")] if destination else [],
                )
                self.assertEqual(
                    tuple(
                        self.db.execute(
                            "SELECT state, cross_project FROM note_attribution "
                            "WHERE session = 's' AND event_ref = ? AND position = ?",
                            (case, index),
                        ).fetchone()
                    ),
                    ("legacy", 0),
                )
        # The shared display ref must never collapse these five distinct note rows.
        self.assertEqual(self.db.execute("SELECT count(*) FROM note_attribution").fetchone()[0], 5)

    def test_old_writer_preference_survives_duplicate_basename(self):
        self.register("one/app", "alpha")
        self.register("two/app", "beta")
        self.db.execute("UPDATE note_rows SET named = 'app'")
        self.upgrade()
        self.assertEqual(self.associations(), [("s", "e", 0, "alpha", "legacy")])

    def test_no_destination_has_no_association(self):
        self.db.execute("UPDATE note_rows SET project = ''")
        self.upgrade()
        self.assertEqual(self.associations(), [])
        self.assertEqual(
            tuple(self.db.execute("SELECT state, cross_project FROM note_attribution").fetchone()),
            ("legacy", 0),
        )

    def test_migration_is_wired_and_second_open_is_unchanged(self):
        self.db.execute("INSERT INTO actions (ref, at, action) VALUES ('n1', '', 'forget')")
        before = list(self.db.iterdump())
        self.db.execute("BEGIN")
        self.assertEqual(migrations.run_steps(self.db, 17), (SCHEMA_VERSION, False))
        self.db.execute("COMMIT")
        after = list(self.db.iterdump())
        self.assertEqual(migrations.run_steps(self.db, SCHEMA_VERSION), (SCHEMA_VERSION, False))
        self.assertEqual(list(self.db.iterdump()), after)
        self.assertEqual(
            [line for line in before if line.startswith('INSERT INTO "actions"')],
            [line for line in after if line.startswith('INSERT INTO "actions"')],
        )

    def test_failure_after_backfill_rolls_back_rows_and_version(self):
        original = migrations.legacy_attributions

        def fail(db):
            original(db)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 17)
            self.assertEqual(db.execute("SELECT count(*) FROM note_projects").fetchone()[0], 1)
            raise RuntimeError("backfill fault")

        before = list(self.db.iterdump())
        self.db.execute("BEGIN")
        with (
            mock.patch.object(migrations, "legacy_attributions", fail),
            self.assertRaisesRegex(RuntimeError, "backfill fault"),
        ):
            migrations.upgrade_18(self.db)
        self.db.execute("ROLLBACK")
        self.assertEqual(list(self.db.iterdump()), before)

    def test_fresh_connection_includes_schema18(self):
        db = connect(self.root / "fresh.db")
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        for table in (
            "note_attribution",
            "note_projects",
            "note_turns",
            "turn_evidence",
            "attribution_turns",
        ):
            self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_upgrade_leaves_peer_notes_and_existing_records_untouched(self):
        self.db.execute(
            "INSERT INTO peer_notes (key, ref, project, type, text, at, origin_device, "
            "origin_tool, origin_session, received_at, state, event_ref) "
            "VALUES ('peer-key', 'peer-ref', 'alpha', 'state', 'Checks pass', '', "
            "'device', 'claude', 'peer-session', '', 'stored', 'peer-event')"
        )
        before = [line for line in self.db.iterdump() if line.startswith("INSERT INTO")]
        with (
            mock.patch("builtins.open", side_effect=AssertionError("opened a file")),
            mock.patch.object(Path, "open", side_effect=AssertionError("opened a file")),
        ):
            self.upgrade()
        after = [
            line
            for line in self.db.iterdump()
            if line.startswith("INSERT INTO")
            and not line.startswith(
                ('INSERT INTO "note_attribution"', 'INSERT INTO "note_projects"')
            )
        ]
        self.assertEqual(after, before)
        self.assertEqual(self.associations(), [("s", "e", 0, "alpha", "legacy")])
        for table in ("note_turns", "turn_evidence", "attribution_turns"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_relation_keys_indexes_and_constraints(self):
        self.upgrade()
        keys = {
            "note_attribution": ["session", "event_ref", "position"],
            "note_projects": ["session", "event_ref", "position", "project"],
            "note_turns": ["session", "event_ref", "position"],
            "turn_evidence": ["session", "turn", "evidence_key"],
            "attribution_turns": ["session", "turn"],
        }
        for table, expected in keys.items():
            with self.subTest(table=table):
                columns = list(self.db.execute(f"PRAGMA table_info({table})"))
                self.assertEqual([r["name"] for r in columns if r["pk"]], expected)
                self.assertTrue(all(r["notnull"] for r in columns))
        for index, expected in (
            ("note_projects_project", ["project", "session", "event_ref", "position"]),
            ("note_turns_turn", ["session", "turn"]),
        ):
            self.assertEqual(
                [r["name"] for r in self.db.execute(f"PRAGMA index_info({index})")], expected
            )
        for table, parent in (
            ("note_attribution", "note_rows"),
            ("note_projects", "note_attribution"),
            ("note_turns", "note_rows"),
        ):
            self.assertEqual(
                [
                    (r["table"], r["from"], r["to"], r["on_delete"])
                    for r in self.db.execute(f"PRAGMA foreign_key_list({table})")
                ],
                [(parent, name, name, "CASCADE") for name in ("session", "event_ref", "position")],
            )
        for sql in (
            "UPDATE note_attribution SET state = 'guessed'",
            "UPDATE note_attribution SET cross_project = 2",
            "UPDATE note_projects SET provenance = 'guessed'",
            "INSERT INTO turn_evidence VALUES ('s', 1, 'k', 'guessed', 'alpha', '/alpha')",
            "INSERT INTO attribution_turns VALUES ('s', 1, 'alpha', 'guessed')",
            "INSERT INTO note_projects VALUES ('s', 'e', 0, 'alpha', 'legacy')",
        ):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql)

    def test_ownership_is_enforced_with_foreign_keys_disabled(self):
        self.upgrade()
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 0)
        for sql in (
            "INSERT INTO note_attribution VALUES ('absent', 'e', 0, 'legacy', 0)",
            "INSERT INTO note_projects VALUES ('absent', 'e', 0, 'alpha', 'legacy')",
            "INSERT INTO note_turns VALUES ('absent', 'e', 0, 123)",
            "UPDATE note_projects SET session = 'absent'",
        ):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql)
        self.db.execute("INSERT INTO note_turns VALUES ('s', 'e', 0, 123)")
        self.db.execute("DELETE FROM note_rows WHERE session = 's' AND event_ref = 'e'")
        for table in ("note_attribution", "note_projects", "note_turns"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_erase_removes_relations_with_foreign_keys_disabled(self):
        self.upgrade()
        self.db.execute("INSERT INTO note_turns VALUES ('s', 'e', 0, 123)")
        self.db.execute("BEGIN")
        actions.scrub(self.db, "n1")
        self.db.execute("COMMIT")
        for table in ("note_attribution", "note_projects", "note_turns"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT text FROM note_rows").fetchone()[0], "")

    def test_note_without_transcript_gets_legacy_association_once(self):
        self.upgrade()
        parsed, _ = parse_reply("tabstop now: Checks pass", "init-manual")
        for _ in range(2):
            self.db.execute("BEGIN")
            ingest.add_notes(self.db, "manual", "init-manual", "alpha", "2026-01-01", parsed, set())
            self.db.execute("COMMIT")
        self.assertEqual(
            self.associations(),
            [
                ("manual", "init-manual", 0, "alpha", "legacy"),
                ("s", "e", 0, "alpha", "legacy"),
            ],
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM note_turns").fetchone()[0], 0)

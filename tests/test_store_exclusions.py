"""Reported defects about excluded projects, each as a test that failed before its fix. Tags: see
readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import readlib
from readlib import NOW, Case, new

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"


class Review(Case):
    legacy = False

    def shape(self, view):
        return (
            [(s.ref, s.project, s.status, s.text) for s in view.statuses],
            [(f.kind, f.project, f.detail) for f in view.findings],
            sorted(view.names.items()),
            sorted(view.roots.items()),
            sorted(view.colliding_projects),
        )

    @new
    def test_1_action_numbers_are_taken_inside_the_write_transaction(self):
        self.talk("s1", "/work/alpha", "tabstop decided: one")
        self.read()
        ref = self.sql("SELECT ref FROM note_rows")[0][0]
        seen = []
        real = self.E.store_meta.next_seq

        def spy(db):
            seen.append(db.in_transaction)
            return real(db)

        with mock.patch("tabstop.store.actions.next_seq", spy):
            self.assertTrue(
                self.E.store_actions.record_action(self.db, ref, "forget", NOW)
            )  # an autocommit connection, as the command line has
        self.assertEqual(
            seen, [True], "the allocator UPDATE and the action INSERT share one write transaction"
        )
        self.assertFalse(self.db.in_transaction)
        seen.clear()
        event = SimpleNamespace(
            ref="solo",
            cwd="/work/alpha",
            root="/work/alpha",
            turn=9,
            at="2026-11-01T10:00:00+00:00",
            who="ai",
            how="reply",
            text="x",
            byte=0,
            inherited=False,
        )
        with mock.patch("tabstop.store.actions.next_seq", spy):
            self.E.store_ingest.store_event(self.db, "s1", event, set(), [])
        self.assertTrue(
            all(seen),
            "a single event written outside a batch is numbered inside its own transaction",
        )
        self.assertFalse(self.db.in_transaction)

    @new
    def test_2_excluded_paths_never_make_a_collision(self):
        self.talk("s1", "/work/alpha", "tabstop decided: one")
        self.read()
        self.scope_only("/work/alpha")
        before = self.shape(self.view())
        self.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            ("/excluded/twin", self.project("/work/alpha")),
        )
        self.assertEqual(
            self.shape(self.view()),
            before,
            "an excluded path sharing an authorized project ID changes nothing",
        )
        self.assertEqual(before[4], [])

    @new
    def test_3_a_note_aimed_at_an_excluded_project_is_decided_by_authorized_metadata_alone(self):
        self.talk("s1", "/work/alpha", "tabstop[secret] decided: aimed")
        self.read()
        self.scope_only("/work/alpha")
        before = self.shape(self.view())
        self.assertEqual(
            [tuple(row) for row in self.sql("SELECT state FROM note_attribution")],
            [("unresolved",)],
            "precondition: with no known project the note is filed nowhere",
        )
        self.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            ("/excluded/secret", self.project("/excluded/secret")),
        )
        after = self.view()
        self.assertEqual(
            self.shape(after)[0:2],
            before[0:2],
            "adding an excluded project named secret changes no status or finding",
        )

    @new
    def test_4_excluded_saved_dependencies_do_not_admit_or_collide(self):
        self.talk("s1", "/work/alpha", "tabstop decided: mine")
        self.read()
        self.scope_only("/work/alpha")
        mine = self.sql("SELECT ref FROM note_rows")[0][0]
        unknown = self.ref("open", "nobody-1")

        def asks(ref):
            try:
                self.E.store_refs.check_ref(self.db, ref, "forget")
                return "ok"
            except self.E.store_errors.UnknownRef as error:
                return str(error).replace(ref, "REF")

        before = (asks(unknown), asks(mine))
        # a saved report that read an excluded message and note
        self.db.execute(
            "INSERT INTO report_deps (report, kind, value, session, turn, event, identity) VALUES "
            "(1, 'note', ?, 'ex-s', 1, 'ex-e', 'other-identity')",
            (unknown,),
        )
        self.db.execute(
            "INSERT INTO report_deps (report, kind, value, session, turn, event, identity) VALUES "
            "(1, 'note', ?, 'ex-s', 1, 'ex-e', 'other-identity')",
            (mine,),
        )
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte, seq) VALUES "
            "('ex-e','ex-s','p','/excluded','/excluded',1,'2026-11-01T10:00:00+00:00','ai','reply','x',0,999)"
        )
        self.assertEqual(
            (asks(unknown), asks(mine)),
            before,
            "saved dependencies of excluded evidence neither admit an unknown ID nor turn a good "
            "one into a collision",
        )

    @new
    def test_5_a_later_hidden_row_keeps_an_authorized_diagnostic(self):
        self.talk("s1", "/work/alpha", "tabstop decided: one")
        self.read()
        self.E.store_ingest.record_problem(
            self.db, "s1", "bad-line", "d", "2026-11-01T10:05:00+00:00"
        )
        self.scope_only("/work/alpha")

        def lines():
            return self.E.render_delta.source_problem_lines(self.db, ("s1",), -1, 10**6)

        before = lines()
        self.assertTrue(before, "precondition: the diagnostic prints")
        self.raw_event("s1", "late", "/excluded", "x", hidden=1)
        self.assertEqual(lines(), before, "no other session rows are consulted")

    @new
    def test_6_unreadable_provenance_is_fixed_when_the_diagnostic_is_made(self):
        self.talk("s1", "/work/alpha", "tabstop decided: one")
        self.read()
        self.db.execute("UPDATE sources SET error = 'boom'")
        self.scope_only("/work/alpha")

        def kinds():
            return [f.kind for f in self.view().findings if f.kind == "unreadable"]

        self.assertEqual(kinds(), ["unreadable"])
        self.raw_event("s1", "late", "/excluded", "x")  # a later excluded event of the session
        self.db.execute("UPDATE sources SET error = 'boom'")  # the unchanged error assigned again
        self.scope_only("/work/alpha")
        self.assertEqual(
            kinds(), ["unreadable"], "the diagnostic keeps the folders it had when it was made"
        )

    @new
    def test_6b_work_only_folders_count_for_unreadable_provenance(self):
        from test_folders import write_work

        self.talk("s1", "/work/alpha", "tabstop decided: one")
        write_work(self, "/excluded", "wx", "s1")
        self.read()
        self.db.execute("UPDATE sources SET error = 'boom'")
        self.scope_only("/work/alpha")
        self.assertEqual(
            [f for f in self.view().findings if f.kind == "unreadable"],
            [],
            "a folder the session only did file changes in is part of the diagnostic's provenance",
        )

    @new
    def test_8_no_python_311_only_exception_api(self):
        self.assertIn(">=3.10", (SRC.parent.parent / "pyproject.toml").read_text().replace(" ", ""))
        found = [
            str(p.relative_to(SRC.parent.parent))
            for p in SRC.rglob("*.py")
            if re.search(r"sys\.exception\(|ExceptionGroup|except\*", p.read_text())
        ]
        self.assertEqual(found, [])


class ExcludedProjects(Case):
    """saved dependencies by recorded folder, and the database-level erase."""

    legacy = False

    def report(self, deps, rid=1):
        self.db.execute(
            "INSERT INTO reports (id, project, name, day, start, end, fingerprint, facts, points, "
            "coverage, model, made_at) VALUES (?, 'p', 'n', '2026-11-0' || ?, 's', 'e', 'f', "
            "'{}', NULL, '{}', 'm', 'now')",
            (rid, rid),
        )
        for kind, value, session, event, identity, cwd in deps:
            self.db.execute(
                "INSERT INTO report_deps (report, kind, value, session, turn, event, identity, "
                "cwd) VALUES (?,?,?,?,1,?,?,?)",
                (rid, kind, value, session, event, identity, cwd),
            )

    def asks(self, ref, action="forget"):
        try:
            self.E.store_refs.check_ref(self.db, ref, action)
            return "ok"
        except self.E.store_errors.UnknownRef as error:
            return str(error).replace(ref, "REF").replace(self.E.store_refs.short_ref(ref), "REF")

    def authorized_store(self):
        self.talk("s1", "/work/alpha", "tabstop decided: mine")
        self.read()
        self.scope_only("/work/alpha")
        return self.sql("SELECT ref FROM note_rows")[0][0]

    @new
    def test_1_a_dependency_counts_iff_its_recorded_folder_is_allowed(self):
        mine = self.authorized_store()
        gone, ex = self.ref("open", "gone-1"), self.ref("open", "ex-1")
        self.report(
            [
                ("note", gone, "g-s", "g-e", "id-a", "/work/alpha"),
                ("note", ex, "x-s", "x-e", "id-b", "/excluded"),
            ]
        )
        self.assertEqual(
            self.asks(gone),
            "ok",
            "evidence read in an allowed folder counts although its message is gone",
        )
        before = (self.asks(gone), self.asks(ex), self.asks(mine))
        self.assertIn(
            "No note or message", before[1], "evidence read in an excluded folder does not admit"
        )
        # excluded and hidden rows that merely share the dependency's session and ref change nothing
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte, seq) VALUES "
            "('g-e','g-s','p','/excluded','/excluded',1,'2026-11-01T10:00:00+00:00','ai','reply','x',0,998)"
        )
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, how, "
            "text, byte, seq) VALUES "
            "('x-e','x-s','p','/work/alpha','/work/alpha',1,1,'2026-11-01T10:00:00+00:00','ai','reply','x',0,999)"
        )
        self.assertEqual(
            (self.asks(gone), self.asks(ex), self.asks(mine)),
            before,
            "absent, excluded and hidden evidence give the same answers",
        )

    @new
    def test_2_collision_by_saved_identity_follows_the_recorded_folder_only(self):
        mine = self.authorized_store()
        self.report([("note", mine, "o-s", "o-e", "other-identity", "/excluded")])
        self.assertEqual(
            self.asks(mine), "ok", "a saved identity read in an excluded folder makes no collision"
        )
        self.db.execute("DELETE FROM report_deps")
        self.report([("note", mine, "o-s", "o-e", "other-identity", "/work/alpha")], rid=2)
        self.assertIn(
            "two different records",
            self.asks(mine),
            "the same identity read in an allowed folder does",
        )

    @new
    def test_3_erase_of_an_excluded_id_with_a_saved_dependency_scrubs_and_records(self):
        self.talk("s1", "/work/alpha", "tabstop decided: PRIVATE_TEXT")
        self.read()
        ref = self.sql("SELECT ref FROM note_rows")[0][0]
        event = self.sql("SELECT event_ref FROM note_rows")[0][0]
        self.report([("note", ref, "s1", event, "i", "/work/alpha")])
        self.scope_only("/work/other")
        self.E.store_actions.erase(self.db, ref)
        self.assertEqual(
            self.sql("SELECT count(*) FROM reports")[0][0], 0, "the dependent report is gone"
        )
        self.assertEqual(
            self.sql("SELECT count(*) FROM actions WHERE ref = ? AND action = 'erase'", ref)[0][0],
            1,
            "the durable erase action exists",
        )
        self.assertEqual(
            {r[0] for r in self.sql("SELECT text FROM event_rows WHERE how = 'reply'")}, {""}
        )
        self.assertEqual({r[0] for r in self.sql("SELECT text FROM note_rows")}, {""})
        self.E.store_scope.add_scope(self.db, "/work/alpha")
        self.assertNotIn(
            "PRIVATE_TEXT",
            " ".join(s.text for s in self.view().statuses),
            "nothing is served after reauthorization",
        )

    @new
    def test_4_erase_of_a_colliding_ref_raises_and_changes_nothing(self):
        self.talk("s1", "/work/alpha", "tabstop decided: one", uuids=["col-1"])
        self.talk("s2", "/work/alpha", "tabstop decided: two", uuids=["col-1"])
        self.read()
        ref = self.ref("decided", "col-1")
        self.report([("note", ref, "s1", "col-1", "i", "/work/alpha")])
        before = self.snapshot_digest()
        with self.assertRaises(self.E.store_errors.UnknownRef):
            self.E.store_actions.erase(self.db, ref)
        self.assertEqual(self.snapshot_digest(), before)

    @new
    def test_5_erase_twice_is_idempotent(self):
        mine = self.authorized_store()
        self.E.store_actions.erase(self.db, mine)
        after = self.snapshot_digest()
        self.E.store_actions.erase(self.db, mine)
        self.assertEqual(self.snapshot_digest(), after)

    @new
    def test_6_the_command_line_erase_checks_inside_its_transaction(self):
        mine = self.authorized_store()
        self.E.store_refs.check_ref(
            self.db, mine, "erase"
        )  # the command's preliminary check passes
        self.E.store_scope.remove_scope(
            self.db, "/work/alpha"
        )  # then the folder is revoked before the erase runs
        before = self.snapshot_digest()
        with self.assertRaises(self.E.store_errors.UnknownRef):
            self.E.store_actions.erase(self.db, mine, strict=True)
        self.assertEqual(
            self.snapshot_digest(),
            before,
            "nothing was erased, so nothing can be reported as erased",
        )


class CodexErase(unittest.TestCase):
    """the Codex erase goes through the same admission, collision refusal and strict recheck as
    every erase."""

    def setUp(self):
        import codexfake as cf
        from test_codex import CodexCase

        self.case = CodexCase("setUp")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        case, self.E = self.case, readlib.impl(False)
        records = [
            cf.context(case.cwd),
            cf.user_item("please plan", "u1"),
            cf.agent_item("Planned.\n\ntabstop decided: first", "a1", "final_answer"),
        ]
        cf.session(case.home, 1, case.cwd, records)
        case.register()
        case.read()
        self.db = case.db
        self.note = self.db.execute("SELECT ref FROM notes ORDER BY position LIMIT 1").fetchone()[0]
        self.message = self.db.execute(
            "SELECT ref, session, cwd, project, root FROM event_rows WHERE session LIKE 'codex:%' "
            "AND how = 'reply' AND text != ''"
        ).fetchone()

    def digest(self):
        return [
            [tuple(r) for r in self.db.execute(q)]
            for q in (
                "SELECT session, ref, text FROM event_rows ORDER BY 1, 2",
                "SELECT ref, text FROM note_rows ORDER BY 1",
                "SELECT * FROM codex_erased",
                "SELECT ref, action FROM actions",
            )
        ]

    def twin(self, session):
        m = self.message
        cursor = self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte, seq) VALUES (?,?,?,?,?,1,'2026-11-01T10:00:00+00:00','ai','reply','a different "
            "text',0,?)",
            (
                m["ref"],
                session,
                m["project"],
                m["root"],
                m["cwd"],
                self.E.store_meta.next_seq(self.db),
            ),
        )
        self.db.execute(
            "INSERT INTO events_search (rowid, text) VALUES (?, 'a different text')",
            (cursor.lastrowid,),
        )
        self.db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (m["cwd"],))

    @new
    def test_1_a_codex_collision_raises_and_changes_nothing(self):
        self.twin("codex:other:thread2")  # another Codex copy of the same ID with other text
        before = self.digest()
        with self.assertRaises(self.E.store_errors.UnknownRef):
            self.E.store_actions.erase(self.db, self.message["ref"])
        self.assertEqual(self.digest(), before)

    @new
    def test_2_a_mixed_codex_and_ordinary_collision_raises_and_changes_nothing(self):
        self.twin("ordinary-session")
        before = self.digest()
        with self.assertRaises(self.E.store_errors.UnknownRef):
            self.E.store_actions.erase(self.db, self.message["ref"])
        self.assertEqual(self.digest(), before)

    @new
    def test_3_a_codex_revocation_between_the_check_and_the_erase_is_refused_under_strict(self):
        self.E.store_refs.check_ref(
            self.db, self.message["ref"], "erase"
        )  # the command's check passes
        self.case.narrow(str(self.case.other))  # then the project is turned off
        before = self.digest()
        with self.assertRaises(self.E.store_errors.UnknownRef):
            self.E.store_actions.erase(self.db, self.message["ref"], strict=True)
        self.assertEqual(self.digest(), before)

    @new
    def test_4_an_excluded_codex_id_under_strict_is_unknown_and_changes_nothing(self):
        self.case.narrow(str(self.case.other))
        before = self.digest()
        with self.assertRaises(self.E.store_errors.UnknownRef):
            self.E.store_actions.erase(self.db, self.note, strict=True)
        self.assertEqual(self.digest(), before)

    @new
    def test_5_an_authorized_codex_erase_still_erases_by_fingerprint(self):
        self.E.store_actions.erase(self.db, self.note, strict=True)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM codex_erased").fetchone()[0] > 0, True
        )
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM event_rows WHERE session LIKE 'codex:%' AND how = 'reply' "
                "AND text != ''"
            ).fetchone()[0],
            0,
        )


if __name__ == "__main__":
    unittest.main()

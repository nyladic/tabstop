"""hooks judge inside the snapshot with the snapshot's membership and facts; a rebuilding preview
trusts no stale table; existence
answers come from authorized rows; init notes keep their allowed_init alternative in reports; a
helper's context never leaks."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest
from unittest import mock

import delta_oracle as delta
import readlib
from readlib import NOW, Case, hook_home, new
from tabstop.cli import snapshot
from tabstop.core import readdelta

R = readlib.readctx()


class Base(Case):
    def setUp(self):
        super().setUp()
        self.talk("a1", "/work/alpha", "tabstop open: fee item", uuids=["h5-a"])
        self.talk("b1", "/work/beta", "tabstop open: beta item", uuids=["h5-b"])
        self.read()
        self.scope_only("/work/alpha")

    def flip(self):
        p = self.E.projects
        return mock.patch.multiple(
            p,
            event_in_scope=lambda *_a, **_k: False,
            in_scope=lambda *_a, **_k: False,
            git_root=lambda *_a, **_k: "/elsewhere",
        )


class Hooks(Base):
    @new
    def test_folder_open_and_session_context_follow_the_snapshot_when_the_resolver_changes(self):
        c = hook_home(self.E, "session")
        ctx = R.ReadContext(self.db)
        try:
            self.assertTrue(c.folder_open(self.db, "/work/alpha"))
            before = c.session_context(self.db, "/work/alpha", "a1", ctx=ctx)
            self.assertTrue(before)
            with self.flip():
                self.assertTrue(
                    c.folder_open(self.db, "/work/alpha"),
                    "folder_open re-judged the folder against the filesystem",
                )
                self.assertEqual(c.session_context(self.db, "/work/alpha", "a1", ctx=ctx), before)
        finally:
            ctx.close()

    @new
    def test_an_inventoried_folder_the_snapshot_excluded_stays_closed(self):
        c = hook_home(self.E, "session")
        ctx = R.ReadContext(self.db)
        try:
            with mock.patch.object(self.E.projects, "event_in_scope", lambda *_a, **_k: True):
                self.assertFalse(c.folder_open(self.db, "/work/beta"))
        finally:
            ctx.close()


class Rebuilding(Base):
    @new
    def test_a_rebuilding_preview_refuses_before_the_builder_and_trusts_no_stale_table(self):
        self.E.projects.ensure_allowed(
            self.db, ["/work/alpha"]
        )  # a table left by an earlier build outside any snapshot
        self.assertIn("/work/alpha", [r[0] for r in self.sql("SELECT cwd FROM allowed_folders")])
        self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('rebuilding', 1)")
        built = []
        self.assertIsNone(
            R.guarded_preview(
                self.db, lambda _ctx: built.append(1) or R.Rendered("OLD AUTHORIZED TEXT")
            )
        )
        self.assertEqual(built, [], "the preview builder ran during a rebuild")

    @new
    def test_a_rebuilding_context_registers_an_empty_decision(self):
        self.E.projects.ensure_allowed(self.db, ["/work/alpha"])
        self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('rebuilding', 1)")
        ctx = R.ReadContext(self.db)
        try:
            self.assertEqual(self.sql("SELECT cwd FROM allowed_folders"), [])
            self.assertEqual(self.sql("SELECT project FROM allowed_init"), [])
        finally:
            ctx.close()


class Existence(Case):
    def setUp(self):
        super().setUp()
        self.talk("a1", "/work/alpha", "tabstop open: fee item", uuids=["x-a"])
        self.talk("b1", "/work/beta", "tabstop open: beta item", uuids=["x-b"])
        self.read()

    @new
    def test_a_project_with_only_excluded_conversation_is_new(self):
        beta = self.project("/work/beta")
        self.scope_only("/work/alpha")
        self.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            ("/work/beta", beta),
        )
        # the project's rows sit in an excluded folder (beta is out of scope): nothing authorized
        # exists for it
        self.assertFalse(self.E.store_refs.has_project(self.db, beta))
        self.assertTrue(self.E.store_refs.has_project(self.db, self.project("/work/alpha")))


    @new
    def test_session_start_says_new_for_a_project_with_only_excluded_content(self):
        c = hook_home(self.E, "session")
        self.scope_only("/work/alpha")
        alpha = self.project("/work/alpha")
        self.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            ("/work/alpha", alpha),
        )
        self.db.execute("UPDATE event_rows SET cwd = '/work/hidden' WHERE cwd = '/work/alpha'")
        self.db.execute("INSERT OR IGNORE INTO folders (cwd) VALUES ('/work/hidden')")
        ctx = R.ReadContext(self.db)
        try:
            text = c.session_context(self.db, "/work/alpha", "zz", ctx=ctx)
        finally:
            ctx.close()
        self.assertIn("a project new to it", text)




class Leak(Base):
    @new
    def test_changes_fast_fallback_context_is_closed_after_a_call_and_after_an_exception(self):

        project = self.project("/work/alpha")
        self.assertIsNone(self.E.projects.open_snapshot(self.db))
        delta._changes_fast(self.db, project, "a1", "", NOW, 0, 1)
        self.assertIsNone(self.E.projects.open_snapshot(self.db))
        with (
            mock.patch.object(readdelta, "delta", side_effect=RuntimeError("boom")),
            self.assertRaises(RuntimeError),
        ):
            delta._changes_fast(self.db, project, "a1", "", NOW, 0, 1)
        self.assertIsNone(self.E.projects.open_snapshot(self.db))
        R.ReadContext(self.db).close()


if __name__ == "__main__":
    unittest.main()


class Explicit(Case):
    """facts are threaded explicitly and keyed by connection, never inferred from process state."""

    def setUp(self):
        super().setUp()
        self.talk("a1", "/work/alpha", "tabstop open: fee item", uuids=["x6-a"])
        self.read()
        self.scope_only("/work/alpha")
        self.other_db = self.E.store_connection.connect(self.dir / "other.db")
        self.addCleanup(self.other_db.close)

    @new
    def test_a_resolver_on_another_connection_never_borrows_a_snapshots_facts(self):
        p = self.E.projects
        ctx = R.ReadContext(self.db)
        try:
            self.assertIsNone(p.snapshot_facts(self.other_db))
            self.assertIs(p.snapshot_facts(self.db), ctx.facts)
            self.assertFalse(hasattr(p, "default_facts"), "process-wide facts inference is gone")
        finally:
            ctx.close()

    @new
    def test_a_second_snapshot_changes_nothing_for_the_first(self):
        p = self.E.projects
        a = R.ReadContext(self.db)
        try:
            first = p.attribute("/work/alpha", "", a.facts, db=self.db)
            b = R.ReadContext(self.other_db)
            try:
                with (
                    mock.patch.object(p, "git_root", lambda *_x, **_k: "/elsewhere"),
                    mock.patch("os.path.realpath", lambda _x, **_k: "/elsewhere"),
                ):
                    self.assertEqual(p.attribute("/work/alpha", "", a.facts, db=self.db), first)
                    self.assertEqual(
                        self.E.hooks_session.real_folder(self.db, "/work/alpha"), "/work/alpha"
                    )
            finally:
                b.close()
            self.assertEqual(p.attribute("/work/alpha", "", a.facts, db=self.db), first)
        finally:
            a.close()

    @new
    def test_a_fresh_resolver_on_a_connection_with_an_open_snapshot_raises(self):
        p = self.E.projects
        ctx = R.ReadContext(self.db)
        try:
            with self.assertRaises(p.SnapshotOpen):
                p.attribute("/work/alpha", "", None, db=self.db)
            with self.assertRaises(p.SnapshotOpen):
                p.event_in_scope("/work/alpha", ["/work/alpha"], None, db=self.db)
            with self.assertRaises(p.SnapshotOpen):
                p.in_scope("/work/alpha", ["/work/alpha"], None, db=self.db)
            with self.assertRaises(
                p.SnapshotOpen
            ):  # the other connection's facts are not this connection's
                p.attribute("/work/alpha", "", p.Facts(), db=self.db)
            p.attribute(
                "/work/alpha", "", None, db=self.other_db
            )  # another connection has no snapshot: a fresh look is fine
        finally:
            ctx.close()

    @new
    def test_overlapping_snapshots_on_two_connections_each_follow_their_own_context(self):
        p = self.E.projects
        self.talk("o1", "/work/alpha", "tabstop open: other store", uuids=["x6-o"])
        a = R.ReadContext(self.db)
        self.E.store_scope.remove_scope(self.other_db, None)  # this store admits nothing
        b = R.ReadContext(self.other_db)
        try:
            self.assertTrue(self.E.hooks_session.folder_open(self.db, "/work/alpha"))
            self.assertFalse(self.E.hooks_session.folder_open(self.other_db, "/work/alpha"))
            self.assertIsNot(a.facts, b.facts)
            self.assertIs(p.snapshot_facts(self.db), a.facts)
            self.assertIs(p.snapshot_facts(self.other_db), b.facts)
        finally:
            b.close()
            a.close()

    @new
    def test_init_authorization_during_construction_uses_the_contexts_own_facts(self):
        p = self.E.projects
        seen = []
        real = p.event_in_scope
        self.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES ('/work/alpha/nested', "
            "'pnest')"
        )

        def spy(cwd, scope, facts=None, db=None):
            seen.append((cwd, facts))
            return real(cwd, scope, facts, db)

        with mock.patch.object(p, "event_in_scope", spy):
            ctx = R.ReadContext(self.db)
        try:
            nested = [f for c, f in seen if c == "/work/alpha/nested"]
            self.assertTrue(
                nested and all(f is ctx.facts for f in nested),
                "init authorization resolved without the context's facts",
            )
        finally:
            ctx.close()


class Resolvers(Case):
    """the CLI's here_project and the prompt hook's folder normalization follow the snapshot."""

    @new
    def test_here_project_inside_a_snapshot_follows_the_snapshots_attribution(self):

        self.talk("a1", "/work/alpha", "tabstop open: fee item", uuids=["r7-a"])
        self.read()
        self.scope_only("/work/alpha")
        p = self.E.projects
        ctx = R.ReadContext(self.db)
        try:
            with mock.patch("os.getcwd", lambda: "/work/alpha"):
                before = snapshot.here_project(self.db)
                self.assertTrue(before)
                with (
                    mock.patch.object(p, "git_root", lambda *_a, **_k: "/elsewhere"),
                    mock.patch("os.path.realpath", lambda _x, **_k: "/elsewhere"),
                ):
                    self.assertEqual(
                        snapshot.here_project(self.db),
                        before,
                        "here_project re-resolved the folder inside the snapshot",
                    )
        finally:
            ctx.close()

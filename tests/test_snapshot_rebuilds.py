"""One coherent snapshot: while a ReadContext is open on a connection its allowed tables are the
only membership. Nothing inside it
rebuilds them or re-judges a folder against the filesystem; a call that tries is refused. report and
standup inputs never carry an
ignored folder's messages."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import unittest
from datetime import date
from unittest import mock

import readlib
from readlib import NOW, Case, new
from tabstop.cli import snapshot
from tabstop.cli.commands import search
from tabstop.core import viewfindings, viewnotes
from tabstop.render import delta

R = readlib.readctx()
DAY = date(2026, 11, 1)


class Snapshot(Case):
    def setUp(self):
        super().setUp()
        self.talk("a1", "/work/alpha", "tabstop open: fee item", uuids=["k3-a"])
        self.read()
        self.scope_only("/work/alpha")
        self.project_id = self.project("/work/alpha")

    def table(self):
        return sorted(row[0] for row in self.db.execute("SELECT cwd FROM allowed_folders"))

    def flip(self):
        """The filesystem's verdict changes while the snapshot is open: everything now judges as out
        of scope."""
        projects = self.E.projects
        return mock.patch.multiple(
            projects, event_in_scope=lambda *_a, **_k: False, in_scope=lambda *_a, **_k: False
        )

    @new
    def test_search_inside_a_snapshot_uses_the_snapshot_set_after_the_verdict_changes(self):
        ctx = R.ReadContext(self.db)
        try:
            before = self.table()
            self.assertIn("/work/alpha", before)
            with self.flip():
                rows = self.E.store_search.search(self.db, "step")
            self.assertTrue(rows, "search lost its results: it re-authorized inside the snapshot")
            self.assertEqual(
                self.table(), before, "allowed_folders was rebuilt inside the snapshot"
            )
            self.assertIn("/work/alpha", ctx.allowed)
        finally:
            ctx.close()


    @new
    def test_eligibility_inside_a_snapshot_follows_the_snapshot_set_not_the_filesystem(self):
        ref = self.sql("SELECT ref FROM event_rows WHERE text != '' LIMIT 1")[0][0]
        ctx = R.ReadContext(self.db)
        try:
            with (
                self.flip(),
                mock.patch.object(self.E.core_projects.Scope, "allows", lambda *_a, **_k: False),
            ):
                self.assertTrue(
                    self.E.store_refs.eligible_ref(self.db, ref),
                    "a folder the snapshot admitted was re-judged against the filesystem",
                )
        finally:
            ctx.close()

    @new
    def test_authorizing_inside_an_open_snapshot_is_refused(self):
        projects = self.E.projects
        ctx = R.ReadContext(self.db)
        try:
            with self.assertRaises(projects.SnapshotOpen):
                projects.authorize_folders(self.db, ["/work/alpha"])
            with self.assertRaises(projects.SnapshotOpen):
                projects.authorize_init(self.db, ["/work/alpha"], frozenset())
        finally:
            ctx.close()
        projects.authorize_folders(
            self.db, ["/work/alpha"]
        )  # outside a snapshot one fresh build is allowed
        self.assertEqual(self.table(), ["/work/alpha"])

    @new
    def test_a_closed_snapshot_no_longer_blocks_authorization(self):
        ctx = R.ReadContext(self.db)
        ctx.close()
        self.E.projects.authorize_folders(self.db, ["/work/alpha"])


class IgnoredSubfolder(Case):
    SECRET = "SECRET-ignored-words"

    def setUp(self):
        super().setUp()
        repo = self.dir / "shop"
        (repo / ".git").mkdir(parents=True)
        (repo / "private").mkdir()
        self.repo, self.sub = str(repo.resolve()), str((repo / "private").resolve())
        # one turn of one project whose second message ran in a subfolder the user ignored
        self.raw_event(
            "s1", "e1", self.repo, "public question", turn=1, who="you", how="typed", root=self.repo
        )
        self.raw_event(
            "s1",
            "e2",
            self.repo,
            "public answer",
            turn=1,
            root=self.repo,
            at="2026-11-01T10:00:01+00:00",
        )
        self.raw_event(
            "s1",
            "e3",
            self.sub,
            self.SECRET,
            turn=1,
            root=self.repo,
            at="2026-11-01T10:00:02+00:00",
        )
        self.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            (self.repo, self.E.projects.project_id(self.repo)),
        )
        self.scope_only(self.repo)
        self.db.execute(
            "INSERT INTO ignored (path, at) VALUES (?, ?)", (self.sub, "2026-11-01T00:00:00+00:00")
        )  # the list itself, as the readers see it (the hide flag is not what protects)
        from tabstop.core import evidence, view

        for module in (
            view,
            evidence,
        ):  # the temp dir is a throwaway folder; this fixture needs a real-looking project
            patch = mock.patch.object(module, "is_throwaway", lambda _path: False)
            patch.start()
            self.addCleanup(patch.stop)

    def collect_text(self):

        from tabstop.core import view as views

        live = core_evidence.collect(self.db, views.view(self.db, NOW), DAY, DAY, {})
        return json.dumps([(live[key].message, live[key].facts) for key in live], default=str)






if __name__ == "__main__":
    unittest.main()

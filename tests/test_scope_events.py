"""Scope is judged for each line that is stored, and a conversation outside it is never opened."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import builtins
import io
import os
import re
import sqlite3
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tabstop.core.projects as tabstop_projects
import tabstop.ingest.reader as tabstop_reader
import tabstop.ingest.repair as tabstop_repair
from fake import FakeSession, dump
from tabstop.core import testruns
from tabstop.hooks import catchup, session
from tabstop.store import batch, connection, meta, reader, scope
from test_cli import RECENT
from test_runs import NOISE, PYTEST_OK, call, result
from test_scope import ScopeTest, Upgrade
from test_store import StoreTest


class Mixed(ScopeTest):
    """A session that starts in an allowed folder and then works in an excluded one."""

    def setUp(self):
        super().setUp()
        self.db = connection.connect(self.dir / "unit.db")
        self.db.execute("DELETE FROM read_scope")
        self.addCleanup(self.db.close)
        scope.add_scope(self.db, str(self.shop))
        patch = mock.patch.object(
            testruns, "is_throwaway", return_value=False
        )  # these folders are under the temporary one
        patch.start()
        self.addCleanup(patch.stop)

    def moving_session(self):
        fake = self.talk(self.shop, "m1", "alpha")
        call(fake, "pytest", "t1")
        result(fake, "t1", "")
        fake.tool_edit()
        fake.cwd = str(self.other)
        fake.typed("beta please")
        fake.ai("tabstop open: beta later")
        fake.tool_edit()
        call(fake, "pytest", "t2")
        result(fake, "t2", "")
        return fake

    def rows(self, sql):
        return [tuple(row) for row in self.db.execute(sql)]

    def test_only_the_lines_that_ran_in_the_chosen_folder_are_stored(self):
        self.moving_session()
        reader.read_all(self.db, self.root)
        self.assertEqual(
            {Path(r[0]).name for r in self.rows("SELECT root FROM event_rows")}, {"shop"}
        )
        self.assertEqual({Path(r[0]).name for r in self.rows("SELECT cwd FROM work")}, {"shop"})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM work"), [(1,)])
        self.assertEqual([r[0] for r in self.rows("SELECT ref FROM test_runs")], ["t1"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM note_rows WHERE text LIKE '%beta%'"), [(0,)]
        )
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM event_rows WHERE text LIKE '%beta%'"), [(0,)]
        )
        self.assertEqual(self.rows("SELECT COUNT(*) FROM scope_skips"), [(1,)])

    def test_widening_reads_the_skipped_source_again_with_nothing_twice(self):
        self.moving_session()
        reader.read_all(self.db, self.root)
        scope.add_scope(self.db, str(self.other))
        reader.read_all(self.db, self.root)
        reader.read_all(self.db, self.root)
        fresh = connection.connect(self.dir / "fresh.db")
        self.addCleanup(fresh.close)
        reader.read_all(fresh, self.root)
        mine, theirs = dump(self.db), dump(fresh)
        for part in ("events", "work", "notes", "search", "problems"):
            self.assertEqual(mine[part], theirs[part], part)
        self.assertEqual(self.rows("SELECT kind FROM problems"), [])

        def both(db, sql):
            return sorted(tuple(r) for r in db.execute(sql))

        self.assertEqual(
            both(self.db, "SELECT ref, result, cwd FROM test_runs"),
            both(fresh, "SELECT ref, result, cwd FROM test_runs"),
        )
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(2,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM scope_skips"), [(0,)])

    def test_widening_to_everything_reads_it_too(self):
        self.moving_session()
        reader.read_all(self.db, self.root)
        self.assertEqual(
            {Path(r[0]).name for r in self.rows("SELECT root FROM event_rows")}, {"shop"}
        )
        scope.add_scope(self.db, None)
        reader.read_all(self.db, self.root)
        self.assertEqual(
            {Path(r[0]).name for r in self.rows("SELECT root FROM event_rows")}, {"shop", "other"}
        )

    def test_a_hook_stores_only_the_chosen_folders_lines(self):
        fake = self.moving_session()
        catchup.read_own(self.db, {"transcript_path": str(fake.path), "session_id": "m1"}, 10**12)
        self.assertEqual(
            {Path(r[0]).name for r in self.rows("SELECT root FROM event_rows")}, {"shop"}
        )
        self.assertEqual([r[0] for r in self.rows("SELECT ref FROM test_runs")], ["t1"])

    def test_repair_stores_only_the_chosen_folders_lines(self):
        self.moving_session()
        scope.add_scope(self.db, None)
        reader.read_all(self.db, self.root)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(2,)])
        scope.remove_scope(self.db, None)
        for table in ("event_rows", "test_runs"):
            self.db.execute(f"DELETE FROM {table}")
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r6:%' OR key LIKE 'r7:%'")
        tabstop_repair.rescan(self.db)
        tabstop_repair.tests(self.db)
        self.assertEqual(
            {Path(r[0]).name for r in self.rows("SELECT root FROM event_rows")}, {"shop"}
        )
        self.assertEqual([r[0] for r in self.rows("SELECT ref FROM test_runs")], ["t1"])

    def test_a_worktree_of_a_chosen_folder_is_read_and_a_stale_one_is_not_opened(self):
        tree = self.dir / "wt"
        tree.mkdir()
        (tree / ".git").write_text(f"gitdir: {self.shop}/.git/worktrees/wt\n")
        fake = FakeSession(
            self.root, "w", cwd=str(tree), folder=tabstop_projects.slug(str(tree)), at=RECENT
        )
        fake.typed("from the tree please")
        reader.read_all(self.db, self.root)
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM event_rows"), [(0,)]
        )  # git has no record of it, so its folder is not a candidate
        (self.shop / ".git" / "worktrees" / "wt").mkdir(parents=True)
        (self.shop / ".git" / "worktrees" / "wt" / "gitdir").write_text(f"{tree}/.git\n")
        reader.read_all(self.db, self.root)
        self.assertEqual(
            {Path(r[0]).name for r in self.rows("SELECT root FROM event_rows")}, {"shop"}
        )


class Opening(ScopeTest):
    def setUp(self):
        super().setUp()
        self.db = connection.connect(self.dir / "unit.db")
        self.db.execute("DELETE FROM read_scope")
        self.addCleanup(self.db.close)
        scope.add_scope(self.db, str(self.shop))

    def opened(self, action):
        seen = []
        real_builtin, real_io = builtins.open, io.open

        def watching(real):
            def inner(file, *args, **kwargs):
                seen.append(str(file))
                return real(file, *args, **kwargs)

            return inner

        with (
            mock.patch.object(builtins, "open", watching(real_builtin)),
            mock.patch.object(io, "open", watching(real_io)),
        ):
            action()
        return seen

    def test_the_folder_name_claude_code_uses(self):
        self.assertEqual(
            tabstop_projects.slug("/home/user/.cache/tool-exec/x"), "-home-user--cache-tool-exec-x"
        )

    def test_a_conversation_outside_the_scope_is_never_opened(self):
        mine = self.talk(self.shop, "s1", "alpha")
        theirs = self.talk(self.other, "s2", "beta")
        with mock.patch.dict(os.environ, {"TABSTOP_TRANSCRIPTS": str(self.root)}):
            seen = self.opened(
                lambda: (tabstop_reader.pending(self.db), reader.read_all(self.db, self.root))
            )
            seen += self.opened(
                lambda: catchup.read_own(
                    self.db, {"transcript_path": str(theirs.path), "session_id": "s2"}, 10**12
                )
            )
        self.assertTrue(any(str(mine.path) in one for one in seen))
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)

    def test_a_folder_that_only_looks_alike_is_never_opened(self):
        like = self.repo("shop-two")
        theirs = self.talk(like, "s3", "gamma")
        with mock.patch.dict(os.environ, {"TABSTOP_TRANSCRIPTS": str(self.root)}):
            seen = self.opened(lambda: reader.read_all(self.db, self.root))
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 0)

    def test_a_folder_above_a_chosen_one_is_not_in_scope(self):
        inner = self.repo("outer/inner")
        (self.dir / "outer" / ".git").mkdir()
        self.talk(self.dir / "outer", "s4", "delta")
        scope.add_scope(self.db, str(inner))
        reader.read_all(self.db, self.root)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 0)
        folders = scope.scope_folders(self.db)
        outer = str((self.dir / "outer").resolve())
        self.assertFalse(tabstop_projects.event_in_scope(outer, folders))
        self.assertFalse(tabstop_projects.event_in_scope(str(self.dir.resolve()), folders))
        self.assertEqual(self.context_for(outer), "")

    def context_for(self, folder):
        return session.session_context(self.db, folder, "none")

    def test_a_subfolder_install_reads_the_whole_repository_and_nothing_outside_it(self):
        app = self.shop / "app" / "src"
        app.mkdir(parents=True)
        scope.add_scope(self.db, str(self.shop / "app"))
        self.assertEqual(scope.scope_folders(self.db), [str(self.shop)])
        fake = FakeSession(
            self.root,
            "a1",
            cwd=str(app),
            folder=tabstop_projects.slug(str(app.resolve())),
            at=RECENT,
        )
        fake.typed("inside please")
        fake.cwd = str(self.shop)
        fake.typed("repository please")
        fake.cwd = str(self.other)
        fake.typed("outside please")
        reader.read_all(self.db, self.root)
        self.assertEqual(
            [r[0] for r in self.db.execute("SELECT text FROM event_rows")],
            ["inside please", "repository please"],
        )


class Race(ScopeTest):
    def setUp(self):
        super().setUp()
        self.db = connection.connect(self.dir / "unit.db")
        self.db.execute("DELETE FROM read_scope")
        self.addCleanup(self.db.close)
        scope.add_scope(self.db, str(self.shop))
        self.fake = self.talk(self.shop, "r1", "alpha")

    def test_a_batch_prepared_before_uninstall_is_not_committed(self):
        prepared = batch.prepare_batch(self.db, self.fake.path, None, "full", None, {})
        self.assertIsNotNone(prepared)
        scope.remove_scope(self.db, str(self.shop))
        self.assertFalse(
            batch.commit_batch(self.db, self.fake.path, prepared, datetime.now(timezone.utc), None)
        )
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)
        self.assertFalse(self.db.in_transaction)

    def test_a_file_queued_before_uninstall_is_not_read(self):
        scope.remove_scope(self.db, str(self.shop))
        reader.read_file(self.db, self.fake.path)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 0)

    def test_every_change_of_scope_is_counted(self):
        before = meta.meta_value(self.db, "scope_generation")
        scope.add_scope(self.db, str(self.other))
        scope.remove_scope(self.db, str(self.other))
        self.assertEqual(meta.meta_value(self.db, "scope_generation"), before + 2)


class HookInASubfolder(Upgrade):
    def test_a_hook_in_a_subfolder_of_a_stored_project_keeps_the_whole_project_on(self):
        app = self.shop / "app"
        self.hook(app / ".claude" / "settings.local.json")
        path = self.old_store([self.shop])
        db = sqlite3.connect(path)
        db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES ('e1','s','p',?,?,1,'2026-11-01T10:00:00Z','you','typed','x',0)",
            (str(self.shop), str(app / "src")),
        )
        db.commit()
        db.close()
        self.assertEqual(self.upgraded(path), [str(self.shop)])


class Install(ScopeTest):
    def test_install_names_the_worktrees_of_the_folder(self):
        tree = self.dir / "wt"
        (self.shop / ".git" / "worktrees" / "wt").mkdir(parents=True)
        (self.shop / ".git" / "worktrees" / "wt" / "gitdir").write_text(f"{tree}/.git\n")
        out = self.run_tabstop("install", "--here", cwd=self.shop).stdout
        self.assertRegex(out, rf"(?m)^worktrees {{3}}{re.escape(str(tree))}$")
        self.assertNotRegex(
            self.run_tabstop("install", "--here", cwd=self.other).stdout, r"(?m)^worktrees "
        )


class Rejudge(StoreTest):
    def test_a_subagent_only_unclear_run_survives_and_is_judged_again(self):
        filtered = "Ran 12 tests in 1.5s\nOK (skipped=2)\nShell cwd was reset to /work/x"
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            main = self.session("main")
            main.typed("go")
            call(main, "pytest", "m1")
            result(main, "m1", NOISE, None)
            sub = self.session("agent-1", folder="proj/main/subagents")
            call(
                sub,
                "python3 -m unittest discover -s tests 2>&1 | grep -E 'Ran|OK'",
                "s1",
                isSidechain=True,
            )
            result(sub, "s1", filtered, isSidechain=True)
            call(sub, "pytest", "s2", isSidechain=True)
            result(sub, "s2", PYTEST_OK, isSidechain=True)
            self.read()
            tabstop_reader.sweeps(self.db)
            self.db.execute("UPDATE test_runs SET result = 'unclear' WHERE ref = 's1'")
            self.db.execute("UPDATE test_runs SET result = 'failed' WHERE ref = 's2'")
            self.db.execute("DELETE FROM meta WHERE key LIKE 'r8:%' OR key = 'repair_8'")
            tabstop_repair.run(self.db)
            tabstop_repair.run(self.db)
            self.assertEqual(
                sorted(self.rows("SELECT ref, result FROM test_runs")),
                [("m1", "unclear"), ("s1", "output says passed"), ("s2", "failed")],
            )
            self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])


if __name__ == "__main__":
    unittest.main()

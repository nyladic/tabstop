"""authorize per distinct folder. Tags: see readlib."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import unittest
from pathlib import Path

import readlib
from fake import FakeSession
from readlib import NOW, Case, new, preserves


def inventory(case):
    return {row[0] for row in case.db.execute("SELECT cwd FROM folders")}


def row_cwds(case):
    found = set()
    for table in ("event_rows", "work", "test_runs"):
        found |= {r[0] for r in case.db.execute(f"SELECT DISTINCT cwd FROM {table}")}
    found |= {r[0] for r in case.db.execute("SELECT current_cwd FROM sources")} | {
        r[0] for r in case.db.execute("SELECT folder FROM sources WHERE folder != ''")
    }
    return found


def write_work(case, cwd, ref="w1", session="tool"):
    """A file change through the product writer, which stamps it and enters its folder."""
    from types import SimpleNamespace

    case.E.store_ingest.store_work(
        case.db,
        session,
        SimpleNamespace(
            ref=ref,
            turn=1,
            cwd=cwd,
            root=cwd,
            at="2026-11-01T10:00:00+00:00",
            byte=0,
            path="",
            outside=0,
            event_ref="",
        ),
        [],
    )


def write_test_run(case, cwd, ref="t1", session="tool"):
    """A settled test run through the product writer (testruns.keep): a call and its result, no
    event of the folder needed."""
    from types import SimpleNamespace

    call = SimpleNamespace(
        ref=ref,
        event_ref="w1",
        cwd=cwd,
        root=cwd,
        at="2026-11-01T10:01:00+00:00",
        command="python -m unittest",
        runner="unittest",
        alone=True,
        marker=False,
        byte=0,
    )
    scan = SimpleNamespace(
        calls=[call], results=[SimpleNamespace(ref=ref, is_error=False, text="ok")]
    )
    case.E.testruns.keep(case.db, session, "x", scan, set(), [])


class Folders(Case):
    def repo(self, name):
        path = self.dir / name
        (path / ".git").mkdir(parents=True)
        return str(path.resolve())

    def two_repos(self):
        a, b = self.repo("a"), self.repo("b")
        self.talk("sa", a, "tabstop open: in a")
        self.talk("sb", b, "tabstop open: in b")
        self.read()
        return a, b

    @new
    def test_folders_filled_by_every_write_path(self):
        self.talk("s1", "/work/alpha", "tabstop open: one")
        self.read()
        self.assertEqual(
            inventory(self),
            {"/work/alpha"} | {c for c in row_cwds(self) if c},
            "fresh ingest: equal",
        )
        self.assertEqual(
            [c[1] for c in self.db.execute("PRAGMA table_info(folders)")], ["cwd"], "one column"
        )
        self.sql(
            "INSERT INTO sources (path, tool, session, folder, project, current_root, "
            "current_cwd, turn, inode, head, read_to, seen_size, seen_mtime, read_at, error) "
            "VALUES ('/x/src.jsonl','claude','sx','/work/source-only','','', "
            "'/work/source-only',0,1,'',0,0,0,'','')"
        )
        self.assertIn("/work/source-only", inventory(self), "source-only rows")
        self.sql("UPDATE event_rows SET cwd = '/work/moved'")
        self.assertIn("/work/moved", inventory(self), "repair-style cwd update")
        write_work(
            self, "/work/work-insert", "w9", "s1"
        )  # through store_work and testruns.keep, which stamp and enter the folder themselves
        self.assertIn("/work/work-insert", inventory(self), "the work writer enters its folder")
        self.sql("UPDATE work SET cwd = '/work/work-moved' WHERE ref = 'w9'")
        write_test_run(self, "/work/test-insert", "tx", "s1")
        self.assertIn("/work/test-insert", inventory(self), "the test-run writer enters its folder")
        self.sql(
            "UPDATE test_runs SET cwd = '/work/test-moved', result = 'failed' WHERE ref = 'tx'"
        )
        self.assertLessEqual(
            {"/work/work-insert", "/work/work-moved", "/work/test-insert", "/work/test-moved"},
            inventory(self),
            "writers on insert, triggers on cwd update, for work and test_runs, with a result "
            "update",
        )
        import importlib

        # a real tool footer (tests/test_data.py FOOTER)
        footer = "\n\n\U0001f9e0 sidekick\n- said: done\n- work: 0046 | done: green | next: push"
        for ident, old in self.sql(
            "SELECT id, text FROM event_rows WHERE how = 'reply' AND text != ''"
        ):  # keep the search index in step with the text, as every product write does
            self.sql(
                "INSERT INTO events_search (events_search, rowid, text) VALUES ('delete', ?, ?)",
                ident,
                old,
            )
            self.sql(
                "UPDATE event_rows SET text = ? WHERE id = ?",
                "Reply with a footer." + footer,
                ident,
            )
            self.sql(
                "INSERT INTO events_search (rowid, text) VALUES (?, ?)",
                ident,
                "Reply with a footer." + footer,
            )
        repair = importlib.import_module(f"{self.E.package}.ingest.repair")
        before = self.sql("SELECT count(*) FROM event_rows WHERE text LIKE '%sidekick%'")[0][0]
        self.assertGreaterEqual(before, 1, "precondition: replies end in a tool footer")
        self.assertGreaterEqual(
            repair.strip_footers(self.db),
            1,
            "the repair rewrote at least one row (its effect, not just a call)",
        )
        self.assertEqual(
            self.sql("SELECT count(*) FROM event_rows WHERE text LIKE '%sidekick%'")[0][0],
            0,
            "and every footer is gone from the stored text",
        )
        repair.run(self.db)  # then the whole repair run (rescan, result rejudge)
        self.assertLessEqual(
            {c for c in row_cwds(self) if c}, inventory(self), "after the real repair run"
        )
        fake = self.session("rw", "/work/rewritten")
        fake.typed("before the rewrite")
        self.read()
        fake.path.write_text("")  # wipe, then rewrite the file with a different folder
        fake2 = FakeSession(
            self.root, "rw", cwd="/work/rewrite2", folder=self.E.projects.slug("/work/rewritten")
        )
        fake2.typed("after the rewrite")
        self.read()
        self.assertLessEqual(
            {"/work/rewritten", "/work/rewrite2"}, inventory(self), "rewrite and wipe paths"
        )
        self.E.store_reader.rebuild(self.db, self.root, force=True)
        self.assertLessEqual(set(row_cwds(self)), inventory(self), "after a full rebuild")

    @new
    def test_folders_filled_by_migration_backfill_from_schema_9(self):
        old = readlib.impl(True)
        path = self.dir / "v9.db"
        db9 = old.store_connection.connect(path)
        db9.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, "
            "how, text, byte) VALUES "
            "('e1','s','p','/r','/work/legacy',1,0,'2026-11-01T10:00:00+00:00','ai','reply','x',0)"
        )
        db9.close()
        db = self.E.store_connection.connect(path)
        self.addCleanup(db.close)
        self.assertEqual({r[0] for r in db.execute("SELECT cwd FROM folders")}, {"/work/legacy"})

    @new
    def test_partial_codex_erase_keeps_inventory(self):
        import codexfake as cf
        from test_codex import CodexCase

        case = CodexCase("setUp")
        case.setUp()
        self.addCleanup(
            case.doCleanups
        )  # CodexCase registers its env patch and temp dir as cleanups on its own instance
        records = [
            cf.context(case.cwd),
            cf.user_item("please plan", "u1"),
            cf.agent_item("Planned.\n\ntabstop open: first", "a1", "final_answer"),
            cf.user_item("and then", "u2"),
            cf.agent_item("More.\n\ntabstop open: second", "a2", "final_answer"),
        ]
        cf.session(case.home, 1, case.cwd, records)
        case.register()
        case.read()
        ref = case.db.execute("SELECT ref FROM notes ORDER BY position LIMIT 1").fetchone()[0]
        case.E = self.E
        self.E.store_actions.erase(case.db, ref)
        folders = {r[0] for r in case.db.execute("SELECT cwd FROM folders")}
        surviving = {r[0] for r in case.db.execute("SELECT DISTINCT cwd FROM event_rows")}
        self.assertTrue(surviving and surviving <= folders)

    @preserves
    def test_tool_only_folder_is_authorized(self):
        project = self.E.projects.project_id("/work/toolonly")
        write_work(
            self, "/work/toolonly"
        )  # work and test rows only, written by the product writers: no event in this folder
        write_test_run(self, "/work/toolonly")
        self.assertEqual(self.sql("SELECT count(*) FROM event_rows")[0][0], 0)
        self.assertEqual(
            len(self.E.testruns.history(self.db, project)),
            1,
            "a folder holding only work and test rows is authorized",
        )
        self.scope_only("/work/other")
        self.assertEqual(
            self.E.testruns.history(self.db, project),
            [],
            "and stops being authorized with the scope",
        )

    @new
    def test_tool_only_folder_inventory(self):
        write_work(self, "/work/toolonly")
        write_test_run(self, "/work/toolonlytests")
        self.assertLessEqual(
            {"/work/toolonly", "/work/toolonlytests"},
            inventory(self),
            "work and test rows alone put their folders in the inventory (their writers)",
        )
        self.assertTrue(
            all(self.sql(f"SELECT seq FROM {t}")[0][0] > 0 for t in ("work", "test_runs")),
            "and stamp them",
        )

    @new
    def test_allowed_set_follows_scope_now(self):
        a, b = self.two_repos()
        authorize = self.E.projects.authorize_folders
        self.scope_only(a)
        self.assertEqual(
            authorize(self.db, self.E.store_scope.scope_folders(self.db)) & {a, b}, {a}
        )
        self.E.store_scope.add_scope(self.db, b)
        self.assertEqual(
            authorize(self.db, self.E.store_scope.scope_folders(self.db)) & {a, b}, {a, b}
        )
        self.E.store_scope.add_scope(self.db, None)
        self.assertLessEqual(
            {a, b, ""},
            authorize(self.db, self.E.store_scope.scope_folders(self.db)),
            "EVERYTHING allows all folders, including ''",
        )
        self.E.store_scope.remove_scope(self.db, None)
        self.E.store_scope.remove_scope(self.db, a)
        self.E.store_scope.remove_scope(self.db, b)
        self.assertEqual(
            authorize(self.db, []), frozenset(), "an empty scope allows nothing, not even ''"
        )

    @new
    def test_new_nested_repository_is_seen_without_scope_change(self):
        a = self.repo("outer")
        sub = Path(a) / "sub"
        sub.mkdir()
        self.talk("sn", str(sub), "tabstop open: nested")
        self.read()
        self.scope_only(a)
        before_generation = self.E.store_meta.meta_value(self.db, "scope_generation")
        authorize = self.E.projects.authorize_folders
        scope = self.E.store_scope.scope_folders(self.db)
        self.assertIn(str(sub), authorize(self.db, scope))
        (sub / ".git").mkdir()
        self.assertNotIn(
            str(sub), authorize(self.db, scope), "a nested repository is a different project now"
        )
        self.assertEqual(
            self.E.store_meta.meta_value(self.db, "scope_generation"), before_generation
        )

    @new
    def test_worktree_pointer_change_is_seen_without_scope_change(self):
        a, b = self.repo("main"), self.repo("other")
        wt = self.dir / "wt"
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {a}/.git/worktrees/wt\n")
        os.makedirs(f"{a}/.git/worktrees/wt")
        self.talk("sw", str(wt), "tabstop open: wt")
        self.read()
        self.scope_only(a)
        authorize, scope = (
            self.E.projects.authorize_folders,
            self.E.store_scope.scope_folders(self.db),
        )
        first = str(wt) in authorize(self.db, scope)
        (wt / ".git").write_text(f"gitdir: {b}/.git/worktrees/wt\n")
        os.makedirs(f"{b}/.git/worktrees/wt")
        self.assertNotEqual(
            first,
            str(wt) in authorize(self.db, scope),
            "the pointer moved the folder between projects",
        )

    @preserves
    def test_empty_cwd_init_note_two_authorized_projects_share_name(self):
        self.talk("s1", "/w1/shop", "tabstop open: a")
        self.talk("s2", "/w2/shop", "tabstop open: b")
        self.read()
        self.raw_event("i1", "init-shop", "", "tabstop state: imported", root="")
        self.raw_note("i1", "init-shop", "s0000beef", "state", "imported", "", named="shop")
        self.assertEqual(
            self.statuses()["s0000beef"].status,
            "unresolved",
            "neither project owns the note, so it names no project and shows nowhere",
        )

    @new
    def test_init_name_owner_set_is_authorized_only(self):
        outputs = []
        for name, with_excluded in (("f5b-without", False), ("f5b-with", True)):
            self.fresh_store(name)
            self.talk("s1", "/w1/shop", "tabstop open: a")
            if with_excluded:
                self.talk("s2", "/w2/shop", "tabstop open: b")
            self.read()
            self.raw_event("i1", "init-shop", "", "tabstop state: imported", root="")
            self.raw_note("i1", "init-shop", "s0000beef", "state", "imported", "", named="shop")
            self.scope_only("/w1/shop")
            project = self.project("/w1/shop")
            self.assertEqual(
                (self.statuses().get("s0000beef") or None) and self.statuses()["s0000beef"].status,
                "standing",
                f"{name}: the authorized project owns the legacy init note and it shows",
            )
            outputs.append(
                (
                    self.E.render_card.card(self.db, project, NOW),
                    self.E.render_status.status_view(self.db, project, NOW),
                    self.E.render_overview.overview(self.db, NOW),
                )
            )
        self.assertEqual(
            outputs[1],
            outputs[0],
            "card, status and overview are byte-identical to the store without the excluded "
            "project",
        )

    @new
    def test_ignored_folder_is_not_allowed_even_under_everything(self):
        self.talk("s1", "/work/alpha", "tabstop open: a")
        self.talk("s2", "/work/ign", "tabstop open: b")
        self.read()
        self.E.store_ingest.record_problem(
            self.db,
            "s2",
            "bad-line",
            "CANARY_diagnostic of the ignored folder",
            "2026-11-01T10:05:00+00:00",
            "",
        )
        self.ignore("/work/ign")
        lines = "\n".join(self.E.render_delta.source_problem_lines(self.db, ("s2",), -1, 10**6))
        self.assertNotIn(
            "CANARY_diagnostic",
            lines,
            "a source-level diagnostic recorded in an ignored folder never prints, even under "
            "EVERYTHING (source diagnostics have no hidden row to compensate)",
        )
        allowed = self.E.projects.authorize_folders(
            self.db, self.E.store_scope.scope_folders(self.db)
        )
        self.assertNotIn(os.path.realpath("/work/ign"), allowed)
        self.assertIn("/work/alpha", allowed)

    @new
    def test_each_folder_checked_once_per_context(self):
        from unittest import mock

        for i in range(6):
            self.talk(f"s{i}", "/work/alpha", *(f"tabstop open: note {i} {n}" for n in range(4)))
        self.talk("sb", "/work/beta", "tabstop open: b")
        self.read()
        folders = (
            len(inventory(self))
            if self.sql("SELECT name FROM sqlite_master WHERE name = 'folders'")
            else 2
        )
        with mock.patch.object(
            self.E.projects, "event_in_scope", wraps=self.E.projects.event_in_scope
        ) as spy:
            self.view()
        self.assertLessEqual(
            spy.call_count,
            folders,
            f"today's view() asks event_in_scope per row ({spy.call_count} calls for {folders} "
            "folders)",
        )
        with mock.patch.object(
            self.E.projects, "event_in_scope", wraps=self.E.projects.event_in_scope
        ) as spy:
            self.E.projects.authorize_folders(self.db, self.E.store_scope.scope_folders(self.db))
        self.assertEqual(spy.call_count, folders, "one event_in_scope call per distinct folder")

    @new
    def test_repeated_reads_within_one_context_authorize_once(
        self,
    ):  # a ReadContext builds the allowed set once for all its reads
        from unittest import mock

        import readlib as rl

        R = rl.readctx()
        self.talk("s1", "/work/alpha", "tabstop open: a", "tabstop open: b")
        self.talk("s2", "/work/beta", "tabstop open: c")
        self.read()
        with mock.patch.object(
            self.E.projects, "event_in_scope", wraps=self.E.projects.event_in_scope
        ) as spy:
            ctx = R.ReadContext(self.db, now=NOW)
            for _ in range(3):
                ctx.gather(R.Seeds(project=self.project("/work/alpha")))
            ctx.close()
        self.assertLessEqual(
            spy.call_count,
            len(inventory(self)),
            "three reads in one context call event_in_scope once per distinct folder in total",
        )

    @new
    def test_inventory_prune_keeps_live_folders(self):
        self.talk("s1", "/work/alpha", "tabstop open: a")
        self.read()
        for index in range(40):
            self.sql("INSERT OR IGNORE INTO folders VALUES (?)", f"/stale/{index}")
        self.E.store_reader.rebuild(self.db, self.root, force=True)
        live = {r[0] for r in self.sql("SELECT DISTINCT cwd FROM event_rows")}
        self.assertLessEqual(live, inventory(self))
        self.assertLessEqual(
            len(inventory(self)), 2 * len(live), "pruned once it exceeds twice the live folders"
        )

    @preserves
    def test_hidden_rows_stay_hidden(self):
        self.talk("s1", "/work/alpha", "tabstop decided: shown")
        self.talk("s2", "/work/ign", "tabstop decided: hidden")
        self.read()
        self.ignore("/work/ign")
        self.assertEqual(
            {
                r[0]
                for r in self.sql("SELECT DISTINCT hidden FROM event_rows WHERE cwd = '/work/ign'")
            },
            set(),  # its turns are deleted
        )
        texts = [s.text for s in self.view().statuses]
        self.assertIn("shown", texts)
        self.assertNotIn("hidden", texts)
        self.E.store_scope.remove_scope(self.db, None)
        self.E.store_scope.add_scope(self.db, None)
        self.assertNotIn(
            "hidden", [s.text for s in self.view().statuses], "scope changes leave rows hidden"
        )
        self.sql("DELETE FROM ignored")
        self.assertEqual(
            {
                r[0]
                for r in self.sql("SELECT DISTINCT hidden FROM event_rows WHERE cwd = '/work/ign'")
            },
            set(),
            "unignore alone brings nothing back",
        )
        self.assertNotIn("hidden", [s.text for s in self.view().statuses])

    @new
    def test_every_allowed_build_clears_the_cache(self):
        """two consecutive builds around a nested-repository change differ, with no cache_clear by
        the caller. Today's surfaces first."""
        a = self.repo("outer")
        sub = Path(a) / "sub"
        sub.mkdir()
        self.talk("sn", str(sub), "tabstop decided: nested note")
        self.read()
        self.scope_only(a)

        def shown():
            return [s.text for s in self.view().statuses]

        self.assertIn("nested note", shown())
        (sub / ".git").mkdir()  # no cache_clear: a long-lived process must see this
        self.assertNotIn(
            "nested note",
            shown(),
            "the view built after the change still uses the cached repository root",
        )
        self.assertNotIn(
            "nested note",
            self.changes(str(sub), "x", "2026-10-01T00:00:00Z"),
            "the hook's text too",
        )
        (sub / ".git").rmdir()
        self.talk("sw", str(sub), "tabstop decided: second nested")
        before = self.E.projects.authorize_folders(
            self.db, self.E.store_scope.scope_folders(self.db)
        )
        (sub / ".git").mkdir()
        self.assertNotEqual(
            before,
            self.E.projects.authorize_folders(self.db, self.E.store_scope.scope_folders(self.db)),
        )


if __name__ == "__main__":
    unittest.main()

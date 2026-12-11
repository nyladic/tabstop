"""Tabstop reads only what the user turned it on for: nothing before install, then everything or the
chosen folders."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

from globalkit import old_global_install
from tabstop.store.schema import SCHEMA_VERSION as CURRENT_SCHEMA

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


import tabstop.core.projects as tabstop_projects
from fake import FakeSession
from tabstop.hooks import catchup
from tabstop.render import text as render_text
from tabstop.store import connection, scope
from tabstop.store import reader as store_reader
from test_cli import RECENT, CliTest


def scope_roots(scope):
    """Every folder a scope reads: each project's root and its git worktrees."""
    return tuple(root for root, _, _ in tabstop_projects.scope_listing(scope))


class ScopeTest(CliTest):
    seeded = False  # the point of these tests is the store a person really starts with

    def setUp(self):
        super().setUp()
        self.home = self.dir / "home"
        self.home.mkdir()
        self.env = {**self.env, "CLAUDE_CONFIG_DIR": str(self.home)}
        self.shop = self.repo("shop")
        self.other = self.repo("other")

    def repo(self, name):
        """A real folder that is a git repository, so it is a project even under the temporary
        folder the tests live in."""
        path = self.dir / name
        (path / ".git").mkdir(parents=True)
        return path

    def talk(self, folder, name, *words):
        fake = FakeSession(
            self.root,
            name,
            cwd=str(folder),
            folder=tabstop_projects.slug(str(folder.resolve())),
            at=RECENT,
        )
        for word in words:
            fake.typed(f"{word} please")
            fake.ai(f"tabstop decided: {word} later")
        return fake

    def store(self, sql):
        db = sqlite3.connect(self.db_path)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def stored_folders(self):
        return sorted({Path(row[0]).name for row in self.store("SELECT root FROM event_rows")})

    def scope(self):
        return sorted(row[0] for row in self.store("SELECT path FROM read_scope"))


class Off(ScopeTest):
    def test_a_new_store_reads_nothing_and_says_what_it_could_read(self):
        self.talk(self.shop, "s1", "alpha")
        self.talk(self.other, "s2", "beta")
        result = self.run_tabstop()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            "\n".join(
                [
                    "Tabstop is off, so it has read nothing.",
                    "It found Claude Code history from 2 folders in "
                    f"{render_text.tilde(str(self.root))}.",
                    "To turn it on for a project, run tabstop install ~/path/to/project.",
                    "To turn it on for this folder, run tabstop install --here.",
                ]
            )
            + "\n",
        )
        self.assertEqual(self.store("SELECT COUNT(*) FROM sources"), [(0,)])
        self.assertEqual(self.store("SELECT COUNT(*) FROM event_rows"), [(0,)])

    def test_json_says_it_is_off(self):
        self.talk(self.shop, "s1", "alpha")
        result = self.run_tabstop("--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual((data["version"], data["off"], data["found_folders"]), (1, True, 1))
        self.assertEqual(
            (data.get("turn_on_everything"), data["turn_on_one_folder"]),
            (None, "tabstop install --here"),
        )
        found = self.run_tabstop("status", "--json", "--rich")
        self.assertTrue(json.loads(found.stdout)["off"], "status")
        found = self.run_tabstop("search", "alpha", "--json", "--rich")
        self.assertTrue(json.loads(found.stdout)["off"])

    def test_the_session_start_card_is_empty_before_install(self):
        self.talk(self.shop, "s1", "alpha")
        result = self.run_tabstop("hook", stdin=json.dumps({"cwd": str(self.shop)}))
        self.assertEqual(result.stdout.strip(), "")
        self.assertEqual(self.store("SELECT COUNT(*) FROM event_rows"), [(0,)])


class Install(ScopeTest):
    def test_install_here_reads_only_that_folder(self):
        self.talk(self.shop, "s1", "alpha")
        self.talk(self.other, "s2", "beta")
        self.assertEqual(self.run_tabstop("install", "--here", cwd=self.shop).returncode, 0)
        self.assertEqual(self.scope(), [str(self.shop.resolve())])
        out = self.run_tabstop("search", "please", "--sources").stdout
        self.assertIn("alpha please", out)
        self.assertNotIn("beta please", out)
        self.assertEqual(self.stored_folders(), ["shop"])
        self.assertEqual(self.store("SELECT COUNT(*) FROM sources"), [(1,)])

    def test_widening_later_reads_the_whole_history_of_the_others(self):
        self.talk(self.shop, "s1", "alpha")
        other = self.talk(self.other, "s2", "beta", "gamma")
        self.run_tabstop("install", "--here", cwd=self.shop)
        self.run_tabstop("search", "alpha")
        other.typed("delta please")
        self.assertNotIn("beta", self.run_tabstop("search", "please").stdout)
        old_global_install(self.env, self.dir)
        self.assertEqual(self.scope(), [tabstop_projects.EVERYTHING, str(self.shop.resolve())])
        out = self.run_tabstop("search", "please").stdout
        self.assertIn("4 messages", out)  # a search lists 3 rows, then "and N more"
        for word in ("alpha", "beta", "gamma", "delta"):
            self.assertIn(f"{word} please", self.run_tabstop("search", f"{word} please").stdout)

    def test_install_a_second_folder_adds_it(self):
        self.talk(self.shop, "s1", "alpha")
        self.talk(self.other, "s2", "beta")
        self.run_tabstop("install", str(self.shop))
        self.run_tabstop("install", str(self.other))
        self.assertEqual(
            self.scope(), sorted([str(self.shop.resolve()), str(self.other.resolve())])
        )
        out = self.run_tabstop("search", "please").stdout
        self.assertIn("alpha please", out)
        self.assertIn("beta please", out)

    def test_uninstall_narrows_what_shows_and_keeps_what_was_stored(self):
        self.talk(self.shop, "s1", "alpha")
        self.talk(self.other, "s2", "beta")
        self.run_tabstop("install", str(self.shop))
        self.run_tabstop("install", str(self.other))
        self.run_tabstop("search", "please")
        before = self.store("SELECT COUNT(*) FROM event_rows")
        self.run_tabstop("uninstall", str(self.other))
        out = self.run_tabstop("search", "please").stdout
        self.assertIn("alpha please", out)
        self.assertNotIn("beta please", out)
        self.assertEqual(self.store("SELECT COUNT(*) FROM event_rows"), before)
        self.run_tabstop("install", str(self.other))
        self.assertIn("beta please", self.run_tabstop("search", "please").stdout)

    def test_uninstall_everything_turns_it_off(self):
        self.talk(self.shop, "s1", "alpha")
        old_global_install(self.env, self.dir)
        self.assertIn("alpha please", self.run_tabstop("search", "please").stdout)
        self.run_tabstop("uninstall", "--global")
        self.assertEqual(self.scope(), [])
        self.assertIn("Tabstop is off", self.run_tabstop("search", "please").stdout)

    def test_ignore_still_wins_over_scope(self):
        self.talk(self.shop, "s1", "alpha", "next")  # a turn counts once it has ended
        self.talk(self.other, "s2", "beta")
        old_global_install(self.env, self.dir)
        self.run_tabstop("ignore", str(self.other))
        out = self.run_tabstop("search", "please").stdout
        self.assertIn("alpha please", out)
        self.assertNotIn("beta please", out)
        self.assertEqual(self.stored_folders(), ["shop"])

    def test_the_overview_and_status_leave_out_folders_that_are_not_on(self):
        self.talk(self.shop, "s1", "alpha")
        self.talk(self.other, "s2", "beta")
        self.run_tabstop("install", str(self.shop))
        self.run_tabstop("install", str(self.other))
        self.run_tabstop("uninstall", str(self.other))
        self.assertNotIn(
            "other",
            self.run_tabstop("status", "other").stdout.lower().replace("see your projects", ""),
        )
        everything = self.run_tabstop("--all").stdout
        self.assertIn("shop", everything)
        self.assertNotIn("other", everything)

    def test_a_session_outside_the_scope_gets_no_card(self):
        self.talk(self.shop, "s1", "alpha")
        self.talk(self.other, "s2", "beta")
        self.run_tabstop("install", str(self.shop))
        self.assertIn("alpha later", self.context(json.dumps({"cwd": str(self.shop)})))
        self.assertEqual(
            self.run_tabstop("hook", stdin=json.dumps({"cwd": str(self.other)})).stdout.strip(), ""
        )

    def test_what_install_says_it_reads(self):
        here = self.run_tabstop("install", "--here", cwd=self.shop).stdout
        flat = " ".join(here.split())
        self.assertIn(
            f"reads {self.shop}, its subfolders and its git worktrees, including ones added later",
            flat,
        )
        self.assertNotIn("for all folders", here)

    def test_uninstalling_one_folder_while_everything_is_on_says_so(self):
        old_global_install(self.env, self.dir)
        out = self.run_tabstop("uninstall", str(self.shop)).stdout
        self.assertIn("still reads all folders", out)
        self.assertIn("ignore", out)

    def test_an_ignored_folder_elsewhere_changes_what_the_every_project_notice_claims(self):
        old_global_install(self.env, self.dir)
        self.run_tabstop("ignore", str(self.other))
        out = " ".join(self.run_tabstop("uninstall", str(self.shop)).stdout.split())
        self.assertIn("still reads every project except ignored folders.", out)
        self.assertIn("To keep this one out, run tabstop ignore", out)
        self.assertNotIn("all folders", out)

    def test_an_uninstalled_project_that_is_itself_ignored_is_said_to_stay_out(self):
        old_global_install(self.env, self.dir)
        self.run_tabstop("ignore", str(self.shop))
        run = self.run_tabstop("uninstall", str(self.shop))
        out = " ".join((run.stdout + run.stderr).split())
        self.assertIn(
            "still reads every project except ignored folders, and this one stays out because "
            "it is ignored.",
            out,
        )
        self.assertNotIn("To keep this one out", out)
        self.assertNotIn("all folders", out)
        self.assertNotIn("covers it", out)
        self.assertIn("as it is ignored", out)
        self.run_tabstop("install", str(self.other), tty=True)
        again = " ".join(self.run_tabstop("uninstall", str(self.shop)).stdout.split())
        self.assertNotIn("still covered", again)
        self.assertIn("this one stays out because it is ignored.", again)

    def test_a_folder_below_an_ignored_one_and_a_lookalike_name(self):
        old_global_install(self.env, self.dir)
        inner = self.shop / "inner"
        (inner / ".git").mkdir(parents=True)
        self.run_tabstop("ignore", str(self.shop))
        out = " ".join(self.run_tabstop("uninstall", str(inner)).stdout.split())
        self.assertIn("this one stays out because it is ignored.", out)
        lookalike = self.dir / "shop2"
        (lookalike / ".git").mkdir(parents=True)
        out = " ".join(self.run_tabstop("uninstall", str(lookalike)).stdout.split())
        self.assertIn("To keep this one out, run tabstop ignore", out)
        self.assertNotIn("is ignored", out)


class Reading(ScopeTest):
    """The same rules below the command line: what a file belongs to, and the older stores."""

    def setUp(self):
        super().setUp()
        self.db = connection.connect(self.dir / "unit.db")
        self.db.execute("DELETE FROM read_scope")
        self.addCleanup(self.db.close)

    def test_a_worktree_belongs_to_its_main_repository(self):
        tree = self.dir / "wt"
        tree.mkdir()
        (tree / ".git").write_text(f"gitdir: {self.shop}/.git/worktrees/wt\n")
        (self.shop / ".git" / "worktrees" / "wt").mkdir(parents=True)
        (self.shop / ".git" / "worktrees" / "wt" / "gitdir").write_text(f"{tree}/.git\n")
        fake = FakeSession(
            self.root, "w", cwd=str(tree), folder=tabstop_projects.slug(str(tree)), at=RECENT
        )
        fake.typed("hello")
        self.assertTrue(scope.readable(self.db, fake.path, [str(self.shop)]))
        self.assertFalse(scope.readable(self.db, fake.path, [str(self.other)]))
        self.assertFalse(scope.readable(self.db, fake.path, []))
        self.assertTrue(scope.readable(self.db, fake.path, [tabstop_projects.EVERYTHING]))

    def test_a_folder_inside_a_chosen_folder_counts(self):
        inner = self.shop / "app" / "src"
        inner.mkdir(parents=True)
        fake = FakeSession(
            self.root, "i", cwd=str(inner), folder=tabstop_projects.slug(str(inner)), at=RECENT
        )
        fake.typed("hello")
        self.assertTrue(scope.readable(self.db, fake.path, [str(self.shop)]))

    def test_what_init_loaded_is_always_read(self):
        with mock.patch.dict(os.environ, {"TABSTOP_DB": str(self.dir / "unit.db")}):
            fake = FakeSession(
                catchup.imports_root(), "init", cwd=str(self.other), folder="x", at=RECENT
            )
            fake.typed("hello")
            self.assertTrue(scope.readable(self.db, fake.path, [str(self.shop)]))

    def test_a_file_that_may_not_be_read_leaves_no_trace(self):
        self.talk(self.other, "s2", "beta")
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)

    def worktree_of(self, repo, name):
        tree = self.dir / name
        tree.mkdir()
        (tree / ".git").write_text(f"gitdir: {repo}/.git/worktrees/{name}\n")
        (repo / ".git" / "worktrees" / name).mkdir(parents=True)
        (repo / ".git" / "worktrees" / name / "gitdir").write_text(f"{tree}/.git\n")
        return tree

    def test_one_read_lists_each_repository_worktrees_once(self):
        """A repository with hundreds of agent worktrees made the overview take minutes: every
        transcript outside the scope read every worktree pointer again, several times."""
        for number in range(3):
            self.worktree_of(self.shop, f"wt{number}")
        for number in range(6):
            self.talk(self.other, f"s{number}", f"word{number}")
        scope.add_scope(self.db, str(self.shop))
        real = tabstop_projects.worktree_pointers
        with mock.patch.object(tabstop_projects, "worktree_pointers", side_effect=real) as listed:
            store_reader.read_all(self.db, self.root)
        self.assertEqual([call.args[0] for call in listed.call_args_list], [str(self.shop)])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)

    def test_one_read_decides_each_transcript_folder_once(self):
        for number in range(6):
            self.talk(self.other, f"s{number}", f"word{number}")
        scope.add_scope(self.db, str(self.shop))
        real = tabstop_projects.could_hold
        with mock.patch.object(tabstop_projects, "could_hold", side_effect=real) as asked:
            store_reader.read_all(self.db, self.root)
        self.assertEqual(asked.call_count, 1)

    def test_every_file_admitted_in_one_read_reads_its_worktree_pointer_again(self):
        tree = self.worktree_of(self.shop, "wt")
        paths = []
        for name in ("s1", "s2"):
            fake = FakeSession(
                self.root, name, cwd=str(tree), folder=tabstop_projects.slug(str(tree)), at=RECENT
            )
            fake.typed("hello")
            paths.append(fake.path)
        real = tabstop_projects.pointed_tree
        with (
            mock.patch.object(tabstop_projects, "pointed_tree", side_effect=real) as read,
            tabstop_projects.one_read(),
        ):
            for path in paths:
                self.assertTrue(scope.readable(self.db, path, [str(self.shop)]))
        self.assertEqual(read.call_count, 3)  # once for the kept list, then once per yes

    def test_a_worktree_made_after_a_read_counts_in_the_next(self):
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root)
        tree = self.worktree_of(self.shop, "late")
        fake = FakeSession(
            self.root, "w", cwd=str(tree), folder=tabstop_projects.slug(str(tree)), at=RECENT
        )
        fake.typed("hello")
        store_reader.read_all(self.db, self.root)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 1)

    def test_turning_a_folder_off_between_reads_is_seen(self):
        self.talk(self.shop, "s1", "alpha")
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root)
        scope.remove_scope(self.db, str(self.shop))
        self.talk(self.shop, "s2", "beta")
        store_reader.read_all(self.db, self.root)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 1)

    def test_turning_a_folder_off_during_a_read_stops_it_at_once(self):
        self.talk(self.shop, "s1", "alpha")
        self.talk(self.shop, "s2", "beta")
        scope.add_scope(self.db, str(self.shop))
        real = store_reader.read_file

        def then_turn_off(*args, **kwargs):
            real(*args, **kwargs)
            scope.remove_scope(self.db, str(self.shop))

        with mock.patch.object(store_reader, "read_file", side_effect=then_turn_off):
            store_reader.read_all(self.db, self.root)
        self.assertEqual(
            [row[0] for row in self.db.execute("SELECT path FROM sources")],
            [str(self.root / tabstop_projects.slug(str(self.shop.resolve())) / "s1.jsonl")],
        )

    def test_a_folder_with_the_same_name_that_appears_during_a_read_is_seen(self):
        """Two folders can share a transcript folder's name (shop/app-x and shop-app/x). The owners
        are found again for every file, so one that appears mid-read makes the name prove
        nothing."""
        inner = self.shop / "app-x"
        inner.mkdir()
        fake = FakeSession(
            self.root, "i", cwd=str(inner), folder=tabstop_projects.slug(str(inner)), at=RECENT
        )
        fake.typed("hello")
        with tabstop_projects.one_read():
            self.assertTrue(scope.readable(self.db, fake.path, [str(self.shop)]))
            (self.dir / "shop-app" / "x").mkdir(parents=True)
            self.assertFalse(scope.readable(self.db, fake.path, [str(self.shop)]))

    def test_a_subfolder_removed_during_a_read_no_longer_admits_its_sessions(self):
        inner = self.shop / "app"
        inner.mkdir()
        fake = FakeSession(
            self.root, "i", cwd=str(inner), folder=tabstop_projects.slug(str(inner)), at=RECENT
        )
        fake.typed("hello")
        with tabstop_projects.one_read():
            self.assertTrue(scope.readable(self.db, fake.path, [str(self.shop)]))
            inner.rmdir()
            self.assertFalse(scope.readable(self.db, fake.path, [str(self.shop)]))

    def test_a_worktree_moved_during_a_read_no_longer_admits_its_old_folder(self):
        """git rewrites the pointer file in place, so the worktrees folder's time may not change."""
        tree = self.worktree_of(self.shop, "wt")
        fake = FakeSession(
            self.root, "w", cwd=str(tree), folder=tabstop_projects.slug(str(tree)), at=RECENT
        )
        fake.typed("hello")
        pointers = self.shop / ".git" / "worktrees"
        with tabstop_projects.one_read():
            self.assertTrue(scope.readable(self.db, fake.path, [str(self.shop)]))
            stamp = pointers.stat().st_mtime_ns
            tree.rename(self.dir / "moved")
            (pointers / "wt" / "gitdir").write_text(f"{self.dir / 'moved'}/.git\n")
            os.utime(pointers, ns=(stamp, stamp))
            self.assertFalse(scope.readable(self.db, fake.path, [str(self.shop)]))

    def test_a_same_name_folder_that_appears_mid_read_stops_the_next_file(self):
        inner = self.shop / "app-x"
        inner.mkdir()
        for name in ("s1", "s2"):
            fake = FakeSession(
                self.root, name, cwd=str(inner), folder=tabstop_projects.slug(str(inner)), at=RECENT
            )
            fake.typed(f"{name} hello")
        scope.add_scope(self.db, str(self.shop))
        real = store_reader.read_file

        def then_a_twin(*args, **kwargs):
            real(*args, **kwargs)
            (self.dir / "shop-app" / "x").mkdir(parents=True, exist_ok=True)

        with mock.patch.object(store_reader, "read_file", side_effect=then_a_twin):
            store_reader.read_all(self.db, self.root)
        self.assertEqual(
            [Path(row[0]).stem for row in self.db.execute("SELECT path FROM sources")], ["s1"]
        )

    def test_a_folder_replaced_by_a_deeper_one_with_the_same_name_is_decided_again(self):
        """shop/a-b-c-d-e and shop/a/b/c/d/e share a transcript folder name, but the second is
        deeper than a session folder is looked for."""
        shallow = self.shop / "a-b-c-d-e"
        shallow.mkdir()
        fake = FakeSession(
            self.root, "d", cwd=str(shallow), folder=tabstop_projects.slug(str(shallow)), at=RECENT
        )
        fake.typed("hello")
        with tabstop_projects.one_read():
            self.assertTrue(scope.readable(self.db, fake.path, [str(self.shop)]))
            shallow.rmdir()
            (self.shop / "a" / "b" / "c" / "d" / "e").mkdir(parents=True)
            self.assertFalse(scope.readable(self.db, fake.path, [str(self.shop)]))

    def test_a_worktree_moved_during_a_read_is_read_at_its_new_place_next_time(self):
        tree = self.worktree_of(self.shop, "wt")
        scope.add_scope(self.db, str(self.shop))
        pointers = self.shop / ".git" / "worktrees"
        moved = self.dir / "moved"
        with tabstop_projects.one_read():
            self.assertEqual(scope_roots([str(self.shop)]), (str(self.shop), str(tree)))
            stamp = pointers.stat().st_mtime_ns
            tree.rename(moved)
            (pointers / "wt" / "gitdir").write_text(f"{moved}/.git\n")
            os.utime(pointers, ns=(stamp, stamp))
        fake = FakeSession(
            self.root, "m", cwd=str(moved), folder=tabstop_projects.slug(str(moved)), at=RECENT
        )
        fake.typed("hello")
        store_reader.read_all(self.db, self.root)
        self.assertEqual(
            [Path(row[0]).stem for row in self.db.execute("SELECT path FROM sources")], ["m"]
        )

    def test_a_folder_made_again_where_a_worktree_moved_from_is_decided_again(self):
        tree = self.worktree_of(self.shop, "wt")
        fake = FakeSession(
            self.root, "w", cwd=str(tree), folder=tabstop_projects.slug(str(tree)), at=RECENT
        )
        fake.typed("hello")
        pointers = self.shop / ".git" / "worktrees"
        with tabstop_projects.one_read():
            self.assertTrue(scope.readable(self.db, fake.path, [str(self.shop)]))
            stamp = pointers.stat().st_mtime_ns
            tree.rename(self.dir / "moved")
            (pointers / "wt" / "gitdir").write_text(f"{self.dir / 'moved'}/.git\n")
            os.utime(pointers, ns=(stamp, stamp))
            tree.mkdir()  # someone else's folder, at the same path
            self.assertFalse(scope.readable(self.db, fake.path, [str(self.shop)]))

    def test_a_folder_made_where_a_worktree_moved_from_is_refused_on_its_first_check(self):
        """Another folder fills the kept worktree list first; the moved worktree's old path is
        checked only after an unrelated folder took its place."""
        tree = self.worktree_of(self.shop, "wt")
        first = self.talk(self.shop, "s1", "alpha")
        late = FakeSession(
            self.root, "w", cwd=str(tree), folder=tabstop_projects.slug(str(tree)), at=RECENT
        )
        late.typed("hello")
        pointers = self.shop / ".git" / "worktrees"
        with tabstop_projects.one_read():
            self.assertTrue(scope.readable(self.db, first.path, [str(self.shop)]))
            tabstop_projects.git_root(str(tree))  # what the process already knew of the old path
            stamp = pointers.stat().st_mtime_ns
            tree.rename(self.dir / "moved")
            (pointers / "wt" / "gitdir").write_text(f"{self.dir / 'moved'}/.git\n")
            os.utime(pointers, ns=(stamp, stamp))
            tree.mkdir()
            self.assertFalse(scope.readable(self.db, late.path, [str(self.shop)]))

    def test_a_worktree_removed_during_a_read_is_no_longer_a_root(self):
        tree = self.worktree_of(self.shop, "gone")
        with tabstop_projects.one_read():
            self.assertIn(str(tree), scope_roots([str(self.shop)]))
            (self.shop / ".git" / "worktrees" / "gone" / "gitdir").unlink()
            (self.shop / ".git" / "worktrees" / "gone").rmdir()
            self.assertNotIn(str(tree), scope_roots([str(self.shop)]))

    def test_a_transcript_read_to_its_end_is_not_asked_about_again(self):
        self.talk(self.shop, "s1", "alpha")
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root)
        with mock.patch.object(store_reader, "readable", side_effect=scope.readable) as asked:
            store_reader.read_all(self.db, self.root)
        self.assertEqual(asked.call_count, 0)

    def test_a_subagent_file_read_to_its_end_is_not_asked_about_again(self):
        fake = self.talk(self.shop, "s1", "alpha")
        deeper = fake.path.parent / "s1" / "subagents" / "agent-a.jsonl"
        deeper.parent.mkdir(parents=True)
        deeper.write_text(fake.path.read_text())
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root, subagents=True)
        with mock.patch.object(store_reader, "readable", side_effect=scope.readable) as asked:
            store_reader.read_all(self.db, self.root, subagents=True)
        self.assertEqual(asked.call_count, 0)

    def test_a_subagent_whose_meta_file_changed_is_asked_about_again(self):
        fake = self.talk(self.shop, "s1", "alpha")
        deeper = fake.path.parent / "s1" / "subagents" / "agent-a.jsonl"
        deeper.parent.mkdir(parents=True)
        deeper.write_text(fake.path.read_text())
        meta = deeper.with_name("agent-a.meta.json")
        meta.write_text(json.dumps({"cwd": str(self.shop)}))
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root, subagents=True)
        meta.write_text(json.dumps({"cwd": str(self.other), "moved": True}))
        with mock.patch.object(store_reader, "readable", side_effect=scope.readable) as asked:
            store_reader.read_all(self.db, self.root, subagents=True)
        self.assertEqual(asked.call_count, 1)

    def test_a_transcript_that_grew_is_read_again(self):
        fake = self.talk(self.shop, "s1", "alpha")
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root)
        before = self.db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0]
        fake.typed("one more thing")
        store_reader.read_all(self.db, self.root)
        after = self.db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0]
        self.assertGreater(after, before)

    def test_a_transcript_queued_for_its_agent_runs_is_not_skipped(self):
        fake = self.talk(self.shop, "s1", "alpha")
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root)
        self.db.execute(
            "INSERT INTO agent_replay (path, size) VALUES (?, ?)",
            (str(fake.path), fake.path.stat().st_size),
        )
        self.db.commit()
        store_reader.read_all(self.db, self.root)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_replay").fetchone()[0], 0)

    def test_a_different_scope_during_a_read_is_decided_again(self):
        self.talk(self.shop, "s1", "alpha")
        path = self.root / tabstop_projects.slug(str(self.shop.resolve())) / "s1.jsonl"
        with tabstop_projects.one_read():
            self.assertTrue(scope.readable(self.db, path, [str(self.shop)]))
            self.assertFalse(scope.readable(self.db, path, [str(self.other)]))

    def test_the_background_reader_lists_only_what_may_be_read(self):
        from tabstop.ingest import reader

        self.talk(self.shop, "s1", "alpha")
        self.talk(self.other, "s2", "beta")
        with mock.patch.dict(os.environ, {"TABSTOP_TRANSCRIPTS": str(self.root)}):
            self.assertEqual(reader.pending(self.db), [])
            scope.add_scope(self.db, str(self.shop))
            self.assertEqual([path.stem for path, *_ in reader.pending(self.db)], ["s1"])

    def test_a_hook_reads_only_a_session_that_may_be_read(self):
        fake = self.talk(self.other, "s2", "beta")
        scope.add_scope(self.db, str(self.shop))
        catchup.read_own(self.db, {"transcript_path": str(fake.path), "session_id": "s2"}, 10**12)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)
        scope.add_scope(self.db, str(self.other))
        catchup.read_own(self.db, {"transcript_path": str(fake.path), "session_id": "s2"}, 10**12)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 1)


class Upgrade(ScopeTest):
    """A store made before scopes existed keeps reading where its hooks already are."""

    def old_store(self, folders=()):
        path = self.dir / "old.db"
        db = connection.connect(path)
        db.execute("DROP TABLE read_scope")
        db.execute("PRAGMA user_version = 7")
        for folder in folders:
            db.execute(
                "INSERT INTO project_paths (path, project) VALUES (?, ?)",
                (str(folder), tabstop_projects.project_id(str(folder))),
            )
        db.close()
        return path

    def hook(self, settings: Path, mark="# tabstop-hook"):
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(
            json.dumps(
                {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": f"x stop {mark}"}]}]}}
            )
        )

    def upgraded(self, path):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.home)}):
            db = connection.connect(path)
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
            return sorted(row[0] for row in db.execute("SELECT path FROM read_scope"))
        finally:
            db.close()

    def test_a_global_hook_means_everything(self):
        self.hook(self.home / "settings.json")
        self.assertEqual(self.upgraded(self.old_store()), [tabstop_projects.EVERYTHING])

    def test_folder_hooks_mean_those_folders_only(self):
        self.hook(self.shop / ".claude" / "settings.local.json", tabstop_projects.HOOK_MARK)
        self.assertEqual(self.upgraded(self.old_store([self.shop, self.other])), [str(self.shop)])

    def test_no_hooks_means_off(self):
        self.assertEqual(self.upgraded(self.old_store([self.shop])), [])

    def test_a_settings_file_without_our_hook_does_not_count(self):
        (self.home / "settings.json").write_text(
            json.dumps(
                {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other stop"}]}]}}
            )
        )
        self.assertEqual(self.upgraded(self.old_store()), [])


if __name__ == "__main__":
    unittest.main()

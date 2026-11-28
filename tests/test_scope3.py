"""Scope is a set of projects: opening, storing, showing, upgrading and correcting all follow the
project, never a lossy folder name."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import builtins
import io
import json
import os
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
from fake import FakeSession
from tabstop.cli.commands import edit, search, show
from tabstop.core import testruns as tabstop_testruns
from tabstop.core import view as tabstop_views
from tabstop.hooks import prompt
from tabstop.render import card, status
from tabstop.store import batch, connection, errors, meta, reader, refs, transactions
from tabstop.store import scope as store_scope
from test_cli import RECENT
from test_data import FOOTER
from test_runs import NOISE, call, result
from test_scope import ScopeTest, Upgrade
from test_store import StoreTest


class Spy(ScopeTest):
    def setUp(self):
        super().setUp()
        self.db = connection.connect(self.dir / "unit.db")
        self.db.execute("DELETE FROM read_scope")
        self.addCleanup(self.db.close)
        store_scope.add_scope(self.db, str(self.shop))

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

    def count(self, table):
        return self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class Opening(Spy):
    """a transcript folder is opened only when its name is exactly a chosen project's, a worktree's
    or a real subfolder's."""

    def read_everything(self):
        with mock.patch.dict(os.environ, {"TABSTOP_TRANSCRIPTS": str(self.root)}):
            return self.opened(
                lambda: (tabstop_reader.pending(self.db), reader.read_all(self.db, self.root))
            )

    def test_a_lookalike_folder_is_never_opened(self):
        like = self.repo("shop-two")
        theirs = self.talk(like, "s3", "gamma")
        mine = self.talk(self.shop, "s1", "alpha")
        seen = self.read_everything()
        self.assertTrue(any(str(mine.path) in one for one in seen))
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)
        self.assertEqual(self.count("event_rows"), 2)

    def test_a_real_subfolder_of_the_project_is_opened(self):
        app = self.shop / "app" / "src"
        app.mkdir(parents=True)
        inside = self.talk(app, "s4", "delta")
        seen = self.read_everything()
        self.assertTrue(any(str(inside.path) in one for one in seen), seen)

    def test_a_subfolder_that_does_not_exist_is_not_opened(self):
        ghost = self.shop / "never"
        theirs = FakeSession(
            self.root, "g", cwd=str(ghost), folder=tabstop_projects.slug(str(ghost)), at=RECENT
        )
        theirs.typed("hello")
        seen = self.read_everything()
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)

    def test_skipped_folders_are_not_candidates(self):
        modules = self.shop / "node_modules" / "pkg"
        modules.mkdir(parents=True)
        theirs = self.talk(modules, "n1", "epsilon")
        seen = self.read_everything()
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)

    def test_two_folders_with_one_slug_open_nothing(self):
        inside = self.shop / "private"
        inside.mkdir()
        outside = self.dir / "shop-private"
        outside.mkdir()
        self.assertEqual(tabstop_projects.slug(str(inside)), tabstop_projects.slug(str(outside)))
        theirs = FakeSession(
            self.root, "c1", cwd=str(outside), folder=tabstop_projects.slug(str(outside)), at=RECENT
        )
        theirs.typed("secret please")
        seen = self.read_everything()
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)
        self.assertEqual(self.count("event_rows"), 0)

    def test_the_same_folder_without_a_collision_is_opened(self):
        inside = self.shop / "private"
        inside.mkdir()
        mine = FakeSession(
            self.root, "c2", cwd=str(inside), folder=tabstop_projects.slug(str(inside)), at=RECENT
        )
        mine.typed("fine please")
        seen = self.read_everything()
        self.assertTrue(any(str(mine.path) in one for one in seen), seen)

    def test_admission_is_checked_again_right_before_the_file_is_opened(self):
        fake = self.talk(self.shop, "r1", "alpha")
        answers = iter([True])  # admitted at the first look, revoked by the next
        with mock.patch(
            "tabstop.store.batch.readable", lambda *_args, **_kwargs: next(answers, False)
        ):
            seen = self.opened(
                lambda: batch.prepare_batch(self.db, fake.path, None, "full", None, {})
            )
        self.assertFalse(any(str(fake.path) in one for one in seen), seen)

    def test_a_nested_independent_repository_is_not_opened(self):
        nested = self.repo("shop/private")
        theirs = FakeSession(
            self.root, "n2", cwd=str(nested), folder=tabstop_projects.slug(str(nested)), at=RECENT
        )
        theirs.typed("nested secret")
        seen = self.read_everything()
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)
        self.assertEqual(self.count("event_rows"), 0)

    def test_two_owners_of_one_slug_inside_the_selection_are_not_opened(self):
        inside = self.shop / "private"
        inside.mkdir()
        twin = self.shop / "pri" / "vate"
        twin.mkdir(parents=True)
        (self.shop / "pri-vate").mkdir()
        one, two = self.shop / "pri-vate", twin
        self.assertEqual(tabstop_projects.slug(str(one)), tabstop_projects.slug(str(two)))
        theirs = FakeSession(
            self.root, "c3", cwd=str(one), folder=tabstop_projects.slug(str(one)), at=RECENT
        )
        theirs.typed("ambiguous")
        seen = self.read_everything()
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)

    def test_the_prompt_hook_does_not_open_a_transcript_the_scope_refuses(self):
        theirs = self.talk(self.other, "s2", "beta")
        data = {"transcript_path": str(theirs.path), "session_id": "s2", "cwd": str(self.shop)}
        seen = self.opened(lambda: prompt.prompt_context(self.db, data, 10**12))
        self.assertFalse(any(str(theirs.path) in one for one in seen), seen)
        self.assertEqual(prompt.first_timestamp(self.db, str(theirs.path)), "")


class Authorizing(Spy):
    """a line is stored by the folder it ran in, never by a root it inherited."""

    def test_a_line_in_a_place_that_is_no_project_is_not_stored_by_an_inherited_root(self):
        away = self.dir / "elsewhere"
        away.mkdir()
        fake = self.talk(self.shop, "m1", "alpha")
        fake.cwd = str(away)
        fake.typed("beta please")
        fake.ai("tabstop open: beta later")
        reader.read_all(self.db, self.root)
        self.assertEqual(
            [row[0] for row in self.db.execute("SELECT text FROM event_rows WHERE who = 'you'")],
            ["alpha please"],
        )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM note_rows WHERE text LIKE '%beta%'").fetchone()[
                0
            ],
            0,
        )

    def test_a_queued_prompt_takes_its_own_folder_not_the_previous_lines(self):
        fake = self.talk(self.shop, "q1", "alpha")
        fake.cwd = str(self.other)
        fake.queued("private B prompt")
        reader.read_all(self.db, self.root)
        texts = [row[0] for row in self.db.execute("SELECT text FROM event_rows WHERE who = 'you'")]
        self.assertEqual(texts, ["alpha please"])

    def test_a_queued_prompt_with_no_folder_of_its_own_is_not_stored_under_a_project_scope(self):
        fake = self.talk(self.shop, "q2", "alpha")
        line = json.dumps(
            {
                "type": "attachment",
                "uuid": "q2-x",
                "timestamp": "2026-11-10T10:00:00Z",
                "attachment": {
                    "type": "queued_command",
                    "prompt": "who knows where",
                    "origin": {"kind": "human"},
                },
            }
        )
        with fake.path.open("a") as file:
            file.write(line + "\n")
        reader.read_all(self.db, self.root)
        self.assertEqual(
            [row[0] for row in self.db.execute("SELECT text FROM event_rows WHERE who = 'you'")],
            ["alpha please"],
        )
        store_scope.add_scope(
            self.db,
            None,
            # everything: an inherited folder is authorized as before, and the skipped source is
            # read
            # again
        )
        self.db.commit()
        reader.read_all(self.db, self.root)
        self.assertIn(
            "who knows where",
            [row[0] for row in self.db.execute("SELECT text FROM event_rows WHERE who = 'you'")],
        )

    def test_a_subfolder_install_turns_on_the_whole_repository(self):
        app = self.shop / "app"
        app.mkdir()
        db = connection.connect(self.dir / "sub.db")
        self.addCleanup(db.close)
        db.execute("DELETE FROM read_scope")
        self.assertEqual(store_scope.add_scope(db, str(app)), str(self.shop))
        self.assertEqual(store_scope.scope_folders(db), [str(self.shop)])
        self.assertTrue(tabstop_projects.event_in_scope(str(self.shop / "other"), [str(self.shop)]))
        self.assertFalse(tabstop_projects.event_in_scope(str(self.other), [str(self.shop)]))
        store_scope.remove_scope(db, str(app))
        self.assertEqual(store_scope.scope_folders(db), [])

    def test_a_folder_in_no_repository_is_its_own_project(self):
        plain = self.dir / "notes"
        (plain / "deep").mkdir(parents=True)
        self.assertEqual(
            tabstop_projects.project_root(str(plain / "deep")),
            str((self.dir / "notes" / "deep").resolve()),
        )
        self.assertTrue(tabstop_projects.event_in_scope(str(plain / "deep"), [str(plain)]))


class Notes(Spy):
    """a note is shown by the folder its own message ran in, whatever project it is addressed to."""

    def narrowed(self):
        """A note written in `other` to the shop, read while everything was on, and then only the
        shop kept."""
        self.talk(self.shop, "a1", "alpha")
        theirs = self.talk(self.other, "b1", "beta")
        self.db.execute("DELETE FROM read_scope")
        store_scope.add_scope(self.db, None)
        reader.read_all(self.db, self.root)
        target = self.db.execute("SELECT ref FROM note_rows WHERE text = 'alpha later'").fetchone()[
            0
        ]
        theirs.ai(
            f"done\ntabstop[shop] decided: private B text\ntabstop[shop] done: {target}: private B "
            "closes it"
        )
        reader.read_all(self.db, self.root)
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM note_rows WHERE text LIKE 'private B%'"
            ).fetchone()[0],
            2,
        )
        store_scope.remove_scope(self.db, None)
        store_scope.add_scope(self.db, str(self.shop))
        return tabstop_projects.project_id(str(self.shop)), target

    def now(self):
        return datetime.now(timezone.utc)


    def test_a_note_loaded_by_init_in_an_older_store_follows_its_named_project(self):
        """Older stores keep init's message with no folder; the user named the project, so that
        project decides."""
        project, _ = self.narrowed()
        other = tabstop_projects.project_id(str(self.other))
        for name, ref in ((project, "init-shop"), (other, "init-other")):
            self.db.execute(
                "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, "
                "text, byte) "
                "VALUES (?, ?, '', '', '', 0, '2026-11-01T10:00:00Z', 'ai', 'reply', 'x', 0)",
                (ref, ref),
            )  # the real shape: no project either
            self.db.execute(
                "INSERT INTO note_rows (session, event_ref, position, ref, project, named, type, "
                "text, target, at) "
                "VALUES (?, ?, 0, ?, '', ?, 'decided', ?, '', '2026-11-01T10:00:00Z')",
                (
                    ref,
                    ref,
                    f"d{ref[-4:]}0000",
                    tabstop_projects.base_name(str(self.shop if name == project else self.other)),
                    f"loaded for {ref}",
                ),
            )  # oldest shape: name only
        self.db.commit()
        texts = " ".join(note.text for note in tabstop_views.view(self.db, self.now()).statuses)
        self.assertIn("loaded for init-shop", texts)
        self.assertNotIn("loaded for init-other", texts)


    def test_the_footer_repair_makes_no_note_from_a_reply_of_a_turned_off_project(self):
        """the one-time footer repair leaves a turned-off project's replies alone."""
        project, _ = self.narrowed()
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) "
            "VALUES ('foot', 'b9', ?, ?, ?, 0, '2026-11-01T10:00:00Z', 'ai', 'reply', ?, 0)",
            (
                project,
                str(self.shop),
                str(self.other),
                "tabstop[shop] decided: footer private text" + FOOTER,
            ),
        )
        self.db.commit()
        before = self.db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0]
        tabstop_repair.strip_footers(self.db)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], before)
        self.assertNotIn(
            "footer private text",
            " ".join(note.text for note in tabstop_views.view(self.db, self.now()).statuses),
        )

    def test_the_footer_repair_stops_for_a_project_turned_off_while_it_runs(self):
        """the scope is read again inside each write, not only when the repair starts."""
        project, _ = self.narrowed()
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) "
            "VALUES ('foot2', 'a9', ?, ?, ?, 0, '2026-11-01T10:00:00Z', 'ai', 'reply', ?, 0)",
            (
                project,
                str(self.shop),
                str(self.shop),
                "tabstop[shop] decided: revoked mid repair" + FOOTER,
            ),
        )
        self.db.commit()
        real_begin = transactions.begin

        def turn_off_first(db, *args, **kwargs):
            db.execute("DELETE FROM read_scope")
            db.commit()
            return real_begin(db, *args, **kwargs)

        with mock.patch.object(transactions, "begin", turn_off_first):
            tabstop_repair.strip_footers(self.db)
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM note_rows WHERE text LIKE 'revoked mid repair%'"
            ).fetchone()[0],
            0,
        )

    def test_a_forget_preview_does_not_list_a_note_from_a_turned_off_project(self):
        _project, target = self.narrowed()
        shown = tabstop_views.preview(self.db, target, "forget", self.now())
        self.assertEqual([note.ref for note, _ in shown], [target])

    def test_runs_and_edits_from_a_turned_off_folder_do_not_count(self):
        project, _ = self.narrowed()
        self.db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
            "source, cwd, root) VALUES (?, 'b1', 'r1', 'e', '2026-11-01T10:00:00Z', 'pytest', "
            "'passed', 's', ?, ?)",
            (project, str(self.other), str(self.shop)),
        )
        self.db.commit()
        self.assertEqual(tabstop_testruns.recent(self.db, project), [])
        self.assertEqual(tabstop_testruns.count(self.db, project), 0)

class Showing(Spy):
    """each row of a turn is authorized on its own."""

    def insert(self, ref, cwd, text, how="reply", who="ai"):
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES (?,?,?,?,?,1,'2026-11-01T10:00:00Z',?,?,?,?)",
            (
                ref,
                "s",
                tabstop_projects.project_id(str(self.shop)),
                str(self.shop),
                cwd,
                who,
                how,
                text,
                len(ref),
            ),
        )
        self.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            (str(self.shop), tabstop_projects.project_id(str(self.shop))),
        )
        self.db.execute(
            "INSERT OR IGNORE INTO folders VALUES (?)", (cwd,)
        )  # note: production writers inventory every event cwd (store_event)
        self.db.execute(
            "INSERT INTO events_search (rowid, text) SELECT id, text FROM event_rows WHERE ref = ?",
            (ref,),
        )
        self.db.commit()

    def shown(self, ref, *flags):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            show.show(self.db, ref, *flags)
        return out.getvalue()

    def test_show_drops_a_member_of_the_turn_that_ran_out_of_scope(self):
        self.insert("aaaaaaaa-1", str(self.shop), "allowed words", "typed", "you")
        self.insert("bbbbbbbb-2", str(self.other), "private words")
        for flags in ((), (True,)):
            text = self.shown("aaaaaaaa-1", *flags)
            self.assertIn("allowed words", text)
            self.assertNotIn("private words", text)

    def test_search_and_show_refuse_a_row_whose_own_folder_is_out_of_scope(self):
        self.insert("cccccccc-3", str(self.other), "private words")
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            search.search(self.db, "private")
        self.assertNotIn("private words", out.getvalue())
        with self.assertRaises(errors.UnknownRef):
            self.shown("cccccccc-3")


class Correcting(Spy):
    """prefixes and corrections reach only records an ordinary command may touch."""

    def insert(self, ref, cwd, text):
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES (?,?,?,?,?,1,'2026-11-01T10:00:00Z','you','typed',?,?)",
            (
                ref,
                "s",
                tabstop_projects.project_id(str(self.shop)),
                str(self.shop),
                cwd,
                text,
                len(ref),
            ),
        )
        self.db.execute(
            "INSERT INTO events_search (rowid, text) SELECT id, text FROM event_rows WHERE ref = ?",
            (ref,),
        )
        self.db.commit()

    def test_a_prefix_never_reaches_an_out_of_scope_record(self):
        self.insert("abcdef0001", str(self.other), "private")
        self.assertEqual(
            refs.resolve_ref(self.db, "abcdef"), "abcdef"
        )  # not resolved to the hidden record
        self.insert("abcdef0002", str(self.shop), "mine")
        self.assertEqual(refs.resolve_ref(self.db, "abcdef"), "abcdef0002")

    def test_an_ambiguity_lists_only_eligible_ids(self):
        self.insert("abcdef0001", str(self.other), "private")
        self.insert("abcdef0002", str(self.shop), "mine")
        self.insert("abcdef0003", str(self.shop), "mine too")
        with self.assertRaises(errors.UnknownRef) as raised:
            refs.resolve_ref(self.db, "abcdef")
        self.assertNotIn("abcdef0001", str(raised.exception))
        self.assertIn("starts 2 IDs", str(raised.exception))

    def test_forget_refuses_an_out_of_scope_record_without_printing_it(self):
        self.insert("abcdef0001", str(self.other), "private words")
        out = io.StringIO()
        with mock.patch("sys.stdout", out), self.assertRaises(errors.UnknownRef):
            edit.correct(self.db, "forget", "abcdef0001", True)
        self.assertNotIn("private", out.getvalue())

    def test_erase_works_on_the_exact_full_id_of_an_out_of_scope_record_and_prints_no_text(self):
        self.insert("abcdef0001", str(self.other), "private words")
        out = io.StringIO()
        with (
            mock.patch("sys.stdout", out),
            self.assertRaises(errors.UnknownRef),
        ):  # a record whose source is excluded answers exactly as an unknown ID does
            edit.correct(self.db, "erase", "abcdef0001", True)
        self.assertNotIn("private", out.getvalue())
        self.assertEqual(
            self.db.execute("SELECT text FROM event_rows WHERE ref = 'abcdef0001'").fetchone()[0],
            "private words",
        )


class Upgrading(Upgrade):
    def event(self, path, root, cwd, ref="e1"):
        db = sqlite3.connect(path)
        db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES (?,'s','p',?,?,1,'2026-11-01T10:00:00Z','you','typed','x',0)",
            (ref, str(root), str(cwd)),
        )
        db.commit()
        db.close()

    def test_a_hook_above_a_repository_turns_on_the_repository_its_sessions_ran_in(self):
        self.hook(self.dir / ".claude" / "settings.local.json")
        path = self.old_store([self.shop, self.other])
        self.event(path, self.shop, self.shop)
        self.assertEqual(self.upgraded(path), [str(self.shop)])

    def test_a_hook_in_a_subfolder_turns_on_the_whole_repository(self):
        app = self.shop / "app"
        self.hook(app / ".claude" / "settings.local.json")
        path = self.old_store([self.shop])
        self.event(path, self.shop, app / "src")
        self.assertEqual(self.upgraded(path), [str(self.shop)])

    def test_a_hook_in_an_unrelated_folder_turns_on_nothing(self):
        stray = self.dir / "stray"
        self.hook(stray / ".claude" / "settings.local.json")
        path = self.old_store([self.shop])
        self.event(path, self.shop, self.shop)
        self.assertEqual(self.upgraded(path), [])


class Install(ScopeTest):
    def test_a_subfolder_install_says_it_reads_the_repository(self):
        app = self.shop / "app"
        app.mkdir()
        out = self.run_tabstop("install", "--here", cwd=app).stdout
        self.assertIn(
            f"reads {self.shop}, its subfolders and its git worktrees, including ones added later, "
            f"because {app} is inside that repository",
            " ".join(out.replace(str(Path.home()), "~").split()),
        )
        self.assertEqual(self.scope(), [str(self.shop)])
        out = self.run_tabstop("uninstall", "--here", cwd=app).stdout
        self.assertIn(f"Turned off for {self.shop}.", out)  # the repository, not the subfolder
        self.assertEqual(self.scope(), [])


class Normalizing(ScopeTest):
    """a store an earlier build left at schema 8 is brought to what this build means, once."""

    def old_store(self):
        path = self.dir / "old8.db"
        db = connection.connect(path)
        db.execute("DELETE FROM read_scope")
        db.execute("DELETE FROM meta WHERE key = 'normalized_3'")
        db.commit()
        return path, db

    def save_report(self, db, day, dep_kind, dep_value, event=""):
        db.execute(
            "INSERT INTO reports (project, name, day, start, end, fingerprint, facts, points, "
            "coverage, model, made_at, final) VALUES ('p', 'n', ?, 's', 'e', 'f', '{}', '[]', "
            "'{}', 'm', 'now', 1)",
            (day,),
        )
        report = db.execute("SELECT id FROM reports WHERE day = ?", (day,)).fetchone()[0]
        db.execute(
            "INSERT INTO report_deps (report, kind, value, event) VALUES (?, ?, ?, ?)",
            (report, dep_kind, dep_value, event),
        )
        db.commit()

    def test_a_subfolder_entry_becomes_its_repository_and_skipped_sources_are_read_again(self):
        app = self.shop / "app"
        app.mkdir()
        path, db = self.old_store()
        talk = self.talk(self.shop, "n1", "alpha")
        db.executemany(
            "INSERT INTO read_scope (path, at) VALUES (?, '2026-11-01T00:00:00Z')",
            [(str(app),), (str(self.shop),)],
        )
        db.execute("INSERT INTO scope_skips (path) VALUES (?)", (str(talk.path),))
        db.execute(
            "INSERT INTO sources (path, tool, session, folder, project, current_root, current_cwd, "
            "turn, inode, head, read_to, seen_size, seen_mtime, read_at, error) "
            "VALUES (?, 'claude', 'n1', 'f', 'p', '', '', 0, 1, '', 5, 5, 5, 'now', '')",
            (str(talk.path),),
        )
        before = meta.meta_value(db, "scope_generation")
        db.commit()
        db.close()
        db = connection.connect(path)
        self.addCleanup(db.close)
        self.assertEqual(store_scope.scope_folders(db), [str(self.shop)])
        self.assertNotEqual(meta.meta_value(db, "scope_generation"), before)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM scope_skips").fetchone()[0], 0)
        generation = meta.meta_value(db, "scope_generation")
        db.close()
        db = connection.connect(path)
        self.assertEqual(
            meta.meta_value(db, "scope_generation"), generation
        )  # a second connect changes nothing

    def test_uninstall_removes_the_project_and_any_older_entry_inside_it(self):
        app = self.shop / "app"
        app.mkdir()
        _path, db = self.old_store()
        self.addCleanup(db.close)
        db.executemany(
            "INSERT INTO read_scope (path, at) VALUES (?, '2026-11-01T00:00:00Z')",
            [(str(app),), (str(self.shop),), (str(self.other),)],
        )
        db.commit()
        store_scope.remove_scope(db, str(app))
        self.assertEqual(store_scope.scope_folders(db), [str(self.other)])

    def test_a_saved_report_resting_on_an_import_is_deleted_and_the_others_stay(self):
        path, db = self.old_store()
        self.save_report(db, "2026-11-01", "event", "init-pxx")
        self.save_report(db, "2026-11-02", "note", "x1", "init-pxx")
        self.save_report(db, "2026-11-03", "event", "real-1")
        db.close()
        db = connection.connect(path)
        self.addCleanup(db.close)
        self.assertEqual([row[0] for row in db.execute("SELECT day FROM reports")], ["2026-11-03"])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM report_deps").fetchone()[0], 1)


class Rejudging(StoreTest):
    def test_each_file_is_admitted_again_right_before_repair_opens_it(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            main = self.session("main")
            main.typed("go")
            call(main, "pytest", "m1")
            result(main, "m1", NOISE, None)
            sub = self.session("agent-1", folder="proj/main/subagents")
            call(sub, "pytest", "s1", isSidechain=True)
            result(sub, "s1", NOISE, None, isSidechain=True)
            self.read()
            tabstop_reader.sweeps(self.db)
            self.db.execute("UPDATE test_runs SET result = 'unclear'")
            self.db.execute("DELETE FROM meta WHERE key LIKE 'r8:%' OR key = 'repair_8'")
            real, real_readable, scanned = tabstop_repair.scan_claude, store_scope.readable, []

            def watching(path, *args, **kwargs):
                scanned.append(Path(path).name)
                return real(path, *args, **kwargs)

            with (
                mock.patch.object(tabstop_repair, "scan_claude", watching),
                mock.patch.object(
                    store_scope,
                    "readable",
                    lambda db, path, scope=None: (
                        "subagents" not in str(path) and real_readable(db, path, scope)
                    ),
                ),
            ):
                tabstop_repair.rejudge(self.db)
            self.assertNotIn("agent-1.jsonl", scanned)

    def test_a_run_whose_result_is_gone_after_a_rewrite_is_kept_unclear(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            main = self.session("main")
            main.typed("go")
            call(main, "pytest", "m1")
            result(main, "m1", NOISE, None)
            self.read()
            self.assertEqual(self.rows("SELECT ref, result FROM test_runs"), [("m1", "unclear")])
            text = main.path.read_text()
            changed = text.replace('"tool_use_id": "m1"', '"tool_use_id": "x1"')
            self.assertNotEqual(text, changed)
            main.path.write_text(changed)
            self.db.execute("DELETE FROM meta WHERE key LIKE 'r8:%' OR key = 'repair_8'")
            tabstop_repair.run(self.db)
            tabstop_repair.run(self.db)
            self.assertEqual(self.rows("SELECT ref, result FROM test_runs"), [("m1", "unclear")])
            self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])


if __name__ == "__main__":
    unittest.main()

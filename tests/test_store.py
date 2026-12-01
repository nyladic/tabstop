"""Every table and column of the store, tested from the first record. Run: python3 -m unittest
discover -s tests"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import hashlib
import multiprocessing
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


import fake as helpers
import tabstop.core.notes as tabstop_notes
import tabstop.core.projects as tabstop_projects
from fake import START, FakeSession
from tabstop.core import view as tabstop_view
from tabstop.core import viewtypes
from tabstop.core.notes import note_ref, parse_reply
from tabstop.ingest import transcript
from tabstop.ingest.transcript import without_footer
from tabstop.render import card as render_card
from tabstop.render import git, overview, status
from tabstop.render import notes as render_notes
from tabstop.render import text as render_text
from tabstop.store import actions, connection, errors, ingest, paths, reader, schema, search, states

NOW = START + timedelta(hours=2)


def unquoted(lines):
    """Quoted messages without the ID each one names after it."""
    import re

    return [re.sub(r" \([^ ()]+\)$", "", line) for line in lines]


class StoreTest(unittest.TestCase):
    """Gives each test its own folder, store and transcripts, and never the real store."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tabstop-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.db = connection.connect(self.dir / "test.db")
        self.addCleanup(self.db.close)

    def session(self, name="s1", **kwargs) -> FakeSession:
        return FakeSession(self.root, name, **kwargs)

    def read(self):
        reader.read_all(self.db, self.root, NOW)

    def rows(self, sql, *args):
        return [tuple(r) for r in self.db.execute(sql, args)]

    def statuses(self, now=NOW):
        return {n.ref: n for n in helpers.compute(self.db, now)[0]}

    def findings(self, now=NOW):
        return helpers.compute(self.db, now)[1]

    def kinds(self):
        return [f.kind for f in self.findings()]

    def ref(self, text):
        return self.rows("SELECT ref FROM notes WHERE text = ?", text)[0][0]


class Contract(StoreTest):
    def test_new_store_has_this_schema_version(self):
        self.assertEqual(
            self.db.execute("PRAGMA user_version").fetchone()[0], schema.SCHEMA_VERSION
        )

    def test_other_schema_version_is_refused_not_patched(self):
        path = self.dir / "old.db"
        connection.connect(path).close()
        old = sqlite3.connect(path)
        old.execute("PRAGMA user_version = 99")
        old.close()
        with self.assertRaises(errors.SchemaMismatch):
            connection.connect(path)

    def test_reopening_keeps_data(self):
        self.session().typed("hello")
        self.read()
        self.db.close()
        self.db = connection.connect(self.dir / "test.db")
        self.assertEqual(len(self.rows("SELECT ref FROM events")), 1)

    def test_tabstop_db_decides_the_path(self):
        with mock.patch.dict(os.environ, {"TABSTOP_DB": str(self.dir / "x.db")}):
            self.assertEqual(paths.default_db_path(), self.dir / "x.db")

    def test_real_path_is_only_the_default(self):
        with mock.patch.dict(os.environ, {"TABSTOP_DB": ""}):
            self.assertEqual(
                paths.default_db_path(), Path.home() / ".local/share/tabstop/tabstop.db"
            )

    def test_wal_switch_waits_for_another_starter(self):
        class Busy:
            calls = 0

            def execute(self, _sql):
                Busy.calls += 1
                if Busy.calls < 3:
                    raise sqlite3.OperationalError("database is locked")

        connection.use_wal(Busy())
        self.assertEqual(Busy.calls, 3)

    def test_wal_switch_gives_up_in_the_end(self):
        class Stuck:
            def execute(self, _sql):
                raise sqlite3.OperationalError("database is locked")

        with (
            mock.patch("tabstop.store.connection.WAL_WAIT_SECONDS", 0),
            self.assertRaises(sqlite3.OperationalError),
        ):
            connection.use_wal(Stuck())

    def test_wal_is_on(self):
        self.assertEqual(self.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_bad_values_are_refused_by_the_table(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "INSERT INTO note_rows "
                "(session,event_ref,position,ref,project,named,type,text,target,at) VALUES "
                "('s','e',0,'r','p','','guess','t','','a')"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO actions (ref, action, at) VALUES ('r','hide','a')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "INSERT INTO event_rows (ref,session,project,root,cwd,turn,at,who,how,text,byte) "
                "VALUES ('r','s','p','','',0,'a','bot','typed','t',0)"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "INSERT INTO event_rows (ref,session,project,root,cwd,turn,at,who,how,text,byte) "
                "VALUES ('r','s','p','','',0,'a','you','said','t',0)"
            )


class Sources(StoreTest):
    def source(self, fake):
        return self.db.execute(
            "SELECT * FROM sources WHERE session = ?", (fake.session,)
        ).fetchone()

    def test_first_record_fills_every_column(self):
        fake = self.session()
        fake.typed("hi")
        self.read()
        row = self.source(fake)
        self.assertEqual(row["path"], str(fake.path))
        self.assertEqual(row["tool"], "claude")
        self.assertEqual(row["session"], "s1")
        self.assertEqual(row["folder"], "/work/alpha")
        self.assertEqual(row["project"], tabstop_projects.project_id("/work/alpha"))
        self.assertEqual((row["current_root"], row["turn"]), ("/work/alpha", 1))
        self.assertEqual(row["inode"], fake.path.stat().st_ino)
        self.assertEqual(row["head"], hashlib.sha1(fake.path.read_bytes()).hexdigest())
        self.assertEqual(row["read_to"], fake.path.stat().st_size)
        self.assertEqual(row["seen_mtime"], fake.path.stat().st_mtime_ns)
        self.assertEqual(row["seen_size"], fake.path.stat().st_size)
        self.assertEqual(row["read_at"], NOW.isoformat())
        self.assertEqual(row["error"], "")

    def test_second_read_changes_nothing(self):
        fake = self.session()
        fake.typed("hi")
        fake.ai("hello")
        self.read()
        before = helpers.dump(self.db)
        ids = self.rows("SELECT id FROM events")
        self.read()
        self.assertEqual(helpers.dump(self.db), before)
        self.assertEqual(
            self.rows("SELECT id FROM events"), ids, "an unchanged file must not be read at all"
        )

    def test_unchanged_file_is_skipped_without_scanning(self):
        fake = self.session()
        fake.typed("hi")
        self.read()
        with mock.patch("tabstop.store.batch.scan_claude") as scan:
            self.read()
        scan.assert_not_called()

    def test_read_carries_on_after_the_last_complete_line(self):
        fake = self.session()
        fake.typed("one")
        fake.ai("reply")
        fake.tool()
        self.read()
        self.assertEqual(self.source(fake)["read_to"], fake.path.stat().st_size)

    def test_half_written_last_line_waits(self):
        fake = self.session()
        fake.typed("one")
        size = fake.path.stat().st_size
        fake.raw(b'{"type":"user","uuid":"half"')
        self.read()
        self.assertEqual(self.source(fake)["read_to"], size)
        self.assertEqual(self.source(fake)["error"], "")
        self.assertEqual(len(self.rows("SELECT ref FROM events")), 1)

    def test_half_written_line_is_read_once_finished(self):
        fake = self.session()
        fake.typed("one")
        fake.raw(b'{"type":"user","uuid":"later","turnOrigin":"human",')
        self.read()
        fake.raw(b'"message":{"content":"two"}}\n')
        self.read()
        self.assertEqual(sorted(r[0] for r in self.rows("SELECT text FROM events")), ["one", "two"])

    def test_broken_line_in_the_middle_shows_and_position_holds(self):
        fake = self.session()
        fake.typed("before")
        size = fake.path.stat().st_size
        fake.raw(b"not json\n")
        fake.typed("after")
        self.read()
        row = self.source(fake)
        self.assertEqual(row["read_to"], size)
        self.assertIn("not valid JSON", row["error"])
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM events")], ["before"])
        self.assertIn("unreadable", self.kinds())

    def test_entry_with_no_message_is_skipped_and_the_file_goes_on(self):
        fake = self.session()
        fake._append({"type": "user"})
        fake.typed("after")
        self.read()
        row = self.source(fake)
        self.assertFalse(row["error"])
        self.assertEqual(row["read_to"], fake.path.stat().st_size)
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM events")], ["after"])

    def test_fixed_file_clears_the_error(self):
        fake = self.session()
        fake.typed("before")
        good = fake.path.read_bytes()
        fake.raw(b"not json\n")
        self.read()
        self.assertTrue(self.source(fake)["error"])
        fake.path.write_bytes(good)
        fake.typed("after")
        self.read()
        self.assertEqual(self.source(fake)["error"], "")
        self.assertEqual(
            sorted(r[0] for r in self.rows("SELECT text FROM events")), ["after", "before"]
        )

    def test_replaced_file_keeps_what_was_read(self):
        fake = self.session()
        fake.typed("old words")
        self.read()
        fake.path.unlink()
        fake.typed("new words")
        self.read()
        self.assertEqual(
            [r[0] for r in self.rows("SELECT text FROM events ORDER BY id")],
            ["old words", "new words"],
        )
        self.assertEqual(self.source(fake)["inode"], fake.path.stat().st_ino)

    def test_shrunk_file_keeps_what_was_read(self):
        fake = self.session()
        fake.typed("first")
        keep = fake.path.read_bytes()
        fake.typed("second")
        self.read()
        with fake.path.open("r+b") as file:
            file.truncate(len(keep))
        self.read()
        self.assertEqual(
            [r[0] for r in self.rows("SELECT text FROM events ORDER BY id")], ["first", "second"]
        )
        self.assertEqual(self.source(fake)["read_to"], len(keep))

    def test_file_rewritten_in_place_is_noticed(self):
        fake = self.session()
        fake.typed("first message")
        self.read()
        size = fake.path.stat().st_size
        with fake.path.open("r+b") as file:
            file.write(
                b"\n" * 5
                + b'{"uuid":"z","type":"user","turnOrigin":"human",'
                + b'"message":{"content":"new"},"cwd":"/work/alpha"}'
                + b" " * size
                + b"\n"
            )
        self.read()
        self.assertEqual(
            [r[0] for r in self.rows("SELECT text FROM events ORDER BY id")],
            ["first message", "new"],
        )

    def test_same_size_same_inode_different_content_is_noticed(self):
        fake = self.session()
        fake.typed("aaaa words")
        self.read()
        data = fake.path.read_bytes()
        changed = data.replace(b"aaaa words", b"bbbb words")
        self.assertEqual(len(changed), len(data))
        with fake.path.open("r+b") as file:
            file.write(changed)
        os.utime(fake.path, ns=(1, 1))
        self.read()
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM events")], ["aaaa words"])
        self.assertIn("changed-text", [r[0] for r in self.rows("SELECT kind FROM problems")])

    def test_interrupted_erase_leaves_nothing_half_done(self):
        fake = self.session()
        uuid = fake.typed("zebraword here")
        self.read()
        real = self.db
        wrapper = mock.Mock(wraps=real)
        wrapper.execute.side_effect = lambda sql, *a: (
            (_ for _ in ()).throw(RuntimeError("boom"))
            if "optimize" in sql
            else real.execute(sql, *a)
        )
        with self.assertRaises(RuntimeError):
            actions.erase(wrapper, uuid, NOW)
        self.assertEqual(self.rows("SELECT ref FROM actions"), [])
        self.assertEqual(len(search.search(self.db, "zebraword")), 1)

    def test_deleted_transcript_keeps_what_was_read(self):
        fake = self.session()
        fake.typed("keep this")
        self.read()
        fake.path.unlink()
        self.read()
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM events")], ["keep this"])
        self.assertEqual(self.source(fake)["error"], "")

    def test_failure_while_storing_rolls_back_and_shows(self):
        fake = self.session()
        fake.typed("one")
        self.read()
        before = self.source(fake)["read_to"]
        fake.typed("two")
        with mock.patch(
            "tabstop.store.batch.store_event", side_effect=RuntimeError("disk trouble")
        ):
            self.read()
        self.assertEqual(self.source(fake)["read_to"], before)
        self.assertIn("disk trouble", self.source(fake)["error"])
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM events")], ["one"])
        self.read()
        self.assertEqual(self.source(fake)["error"], "")
        self.assertEqual(sorted(r[0] for r in self.rows("SELECT text FROM events")), ["one", "two"])

    def test_failure_halfway_through_a_file_stores_none_of_it(self):
        fake = self.session()
        fake.typed("one")
        fake.typed("two")
        real = ingest.store_event
        calls = []

        def fail_second(*args):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("disk trouble")
            real(*args)

        with mock.patch("tabstop.store.batch.store_event", side_effect=fail_second):
            self.read()
        self.assertEqual(self.rows("SELECT text FROM events"), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events_search").fetchone()[0], 0)
        self.assertIn("disk trouble", self.source(fake)["error"])

    def test_different_file_sharing_a_long_start_is_noticed(self):
        fake = self.session()
        fake.typed("x" * 10000)
        keep = fake.path.read_bytes()
        moment = fake.at
        fake.typed("old second message")
        self.read()
        spare = fake.path.with_suffix(".keep")
        fake.path.rename(spare)
        fake.path.write_bytes(keep)
        fake.count, fake.at = 1, moment
        fake.typed("new second message")
        fake.typed("and a third")
        spare.unlink()
        self.read()
        texts = [r[0] for r in self.rows("SELECT text FROM events")]
        self.assertIn("old second message", texts)
        self.assertNotIn("new second message", texts)
        self.assertIn("and a third", texts)
        self.assertIn("changed-text", [r[0] for r in self.rows("SELECT kind FROM problems")])

    def test_equal_length_rewrite_far_into_the_file_is_noticed(self):
        fake = self.session()
        fake.typed("x" * 10000)
        fake.typed("old second")
        self.read()
        data = fake.path.read_bytes()
        with fake.path.open("r+b") as file:
            file.write(data.replace(b"old second", b"new second"))
        os.utime(fake.path, ns=(1, 1))
        self.read()
        texts = [r[0] for r in self.rows("SELECT text FROM events")]
        self.assertIn("old second", texts)
        self.assertNotIn("new second", texts)
        self.assertIn("changed-text", [r[0] for r in self.rows("SELECT kind FROM problems")])

    def test_shrunk_long_file_keeps_what_was_read(self):
        fake = self.session()
        fake.typed("x" * 10000)
        keep = fake.path.stat().st_size
        fake.typed("second")
        self.read()
        with fake.path.open("r+b") as file:
            file.truncate(keep)
        self.read()
        self.assertEqual(len(self.rows("SELECT ref FROM events")), 2)
        self.assertEqual(self.source(fake)["read_to"], keep)

    def test_broken_file_is_not_scanned_again_until_it_changes(self):
        fake = self.session()
        fake.typed("before")
        fake.raw(b"not json\n")
        self.read()
        with mock.patch("tabstop.store.batch.scan_claude") as scan:
            self.read()
        scan.assert_not_called()
        self.assertIn("unreadable", self.kinds())

    def test_failure_on_a_new_file_still_shows(self):
        fake = self.session()
        fake.typed("one")
        with mock.patch(
            "tabstop.store.batch.store_event", side_effect=RuntimeError("disk trouble")
        ):
            self.read()
        self.assertIn("disk trouble", self.source(fake)["error"])

    def test_unknown_format_is_reported_when_prompts_vanish(self):
        fake = self.session()
        for number in range(6):
            fake.typed(f"message {number}", origin=None)
        self.read()
        self.assertIn("unknown transcript format", self.source(fake)["error"])

    def test_a_session_of_only_local_commands_is_not_an_unknown_format(self):
        fake = self.session()
        for _ in range(3):
            fake.typed("<command-name>/login</command-name>", origin=None)
            fake.typed("<local-command-stdout>Login successful</local-command-stdout>", origin=None)
        self.read()
        self.assertEqual(self.source(fake)["error"], "")

    def test_huge_file_with_no_conversation_is_reported(self):
        fake = self.session()
        fake.meta()
        with mock.patch("tabstop.ingest.transcript.UNKNOWN_FORMAT_BYTES", 10):
            self.read()
        self.assertIn("unknown transcript format", self.source(fake)["error"])

    def test_small_file_with_no_conversation_is_fine(self):
        fake = self.session()
        fake.meta()
        self.read()
        self.assertEqual(self.source(fake)["error"], "")

    def test_subagent_files_are_never_listed(self):
        fake = self.session()
        fake.typed("main")
        deeper = fake.path.parent / "s1" / "subagents" / "agent.jsonl"
        deeper.parent.mkdir(parents=True)
        deeper.write_text("not even json\n")
        self.assertEqual(reader.transcript_paths(self.root), [fake.path])


class Projects(StoreTest):
    def git(self, *args, cwd):
        subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )

    def repo(self):
        repo = self.dir / "MyRepo"
        repo.mkdir()
        self.git("init", cwd=repo)
        self.git("commit", "--allow-empty", "-m", "first", cwd=repo)
        return repo

    def test_folder_with_no_repo_is_its_own_project(self):
        self.assertEqual(tabstop_projects.attribute("/work/Plain"), "/work/Plain")

    def test_no_folder_stays_where_it_was(self):
        self.assertEqual(tabstop_projects.attribute(""), "")
        self.assertEqual(tabstop_projects.attribute("", "/work/alpha"), "/work/alpha")

    def test_subfolder_belongs_to_the_repo(self):
        repo = self.repo()
        (repo / "a" / "b").mkdir(parents=True)
        self.assertEqual(tabstop_projects.attribute(str(repo / "a" / "b")), os.path.realpath(repo))

    def test_two_worktrees_are_one_project(self):
        repo = self.repo()
        self.git("worktree", "add", "-b", "one", str(self.dir / "wt-one"), cwd=repo)
        self.git("worktree", "add", "-b", "two", str(self.dir / "wt-two"), cwd=repo)
        self.assertEqual(
            tabstop_projects.attribute(str(self.dir / "wt-one")), os.path.realpath(repo)
        )
        self.assertEqual(
            tabstop_projects.attribute(str(self.dir / "wt-two")), os.path.realpath(repo)
        )

    def test_deleted_claude_worktree_still_finds_the_repo(self):
        repo = self.repo()
        self.assertEqual(
            tabstop_projects.attribute(str(repo / ".claude" / "worktrees" / "gone")),
            os.path.realpath(repo),
        )

    def test_event_project_follows_the_folder_when_a_session_moves(self):
        fake = self.session(cwd="/work/alpha")
        fake.typed("in alpha")
        fake.cwd = "/work/beta"
        fake.typed("in beta")
        self.read()
        alpha, beta = (
            tabstop_projects.project_id("/work/alpha"),
            tabstop_projects.project_id("/work/beta"),
        )
        self.assertEqual(
            self.rows("SELECT text, project FROM events ORDER BY byte"),
            [("in alpha", alpha), ("in beta", beta)],
        )
        self.assertEqual(self.rows("SELECT project FROM sources"), [(beta,)])


class Events(StoreTest):
    def events(self):
        return self.rows("SELECT who, how, text FROM events ORDER BY byte, id")

    def test_first_record_fills_every_column(self):
        fake = self.session()
        uuid = fake.typed("hello there")
        self.read()
        row = self.db.execute("SELECT * FROM events").fetchone()
        self.assertEqual(row["ref"], uuid)
        self.assertEqual(row["session"], "s1")
        self.assertEqual(
            (row["project"], row["root"], row["cwd"], row["turn"]),
            (tabstop_projects.project_id("/work/alpha"), "/work/alpha", "/work/alpha", 1),
        )
        self.assertEqual(row["at"], "2026-11-01T10:01:00Z")
        self.assertEqual(
            (row["who"], row["how"], row["text"], row["byte"]), ("you", "typed", "hello there", 0)
        )

    def test_every_text_of_a_turn_is_kept(self):
        fake = self.session()
        fake.typed("do it")
        fake.ai("working on it")
        fake.tool()
        fake.ai("done now")
        fake.typed("thanks")
        self.read()
        self.assertEqual(
            self.events(),
            [
                ("you", "typed", "do it"),
                ("ai", "reply", "working on it"),
                ("ai", "reply", "done now"),
                ("you", "typed", "thanks"),
            ],
        )

    def test_later_text_never_replaces_earlier_text(self):
        fake = self.session()
        fake.typed("do it")
        fake.ai("working on it")
        self.read()
        self.assertEqual(self.events()[-1], ("ai", "reply", "working on it"))
        fake.tool()
        fake.ai("really done")
        self.read()
        self.assertEqual(
            self.events(),
            [
                ("you", "typed", "do it"),
                ("ai", "reply", "working on it"),
                ("ai", "reply", "really done"),
            ],
        )

    def test_picked_answer_keeps_its_question(self):
        fake = self.session()
        fake.ai("which one?")
        fake.pick({"Which colour?": "Red", "Which size?": "Big"})
        self.read()
        self.assertEqual(
            self.events(),
            [
                ("ai", "reply", "which one?"),
                ("ai", "asked", "Which colour?"),
                ("you", "picked", "Red"),
                ("ai", "asked", "Which size?"),
                ("you", "picked", "Big"),
            ],
        )

    def test_each_answer_has_its_own_ref(self):
        fake = self.session()
        uuid = fake.pick({"Q1": "A1", "Q2": "A2"})
        self.read()
        self.assertEqual(
            sorted(r[0] for r in self.rows("SELECT ref FROM events")),
            sorted([f"{uuid}:q0", f"{uuid}:a0", f"{uuid}:q1", f"{uuid}:a1"]),
        )

    def test_compaction_summary_is_left_out(self):
        fake = self.session()
        fake.typed(
            "This session is being continued from a previous conversation", isCompactSummary=True
        )
        self.read()
        self.assertEqual(self.events(), [])

    def test_subagent_lines_are_left_out(self):
        fake = self.session()
        fake.typed("subagent prompt", isSidechain=True)
        fake.ai("subagent reply\ntabstop decided: never count this", isSidechain=True)
        self.read()
        self.assertEqual(self.events(), [])
        self.assertEqual(self.rows("SELECT ref FROM notes"), [])

    def test_tool_output_is_never_stored(self):
        fake = self.session()
        fake.typed("run it")
        fake.tool()
        self.read()
        self.assertEqual(self.events(), [("you", "typed", "run it")])

    def test_other_entry_types_are_ignored(self):
        fake = self.session()
        fake.meta("ai-title")
        fake.meta("custom-title")
        fake.typed("hi")
        self.read()
        self.assertEqual(self.events(), [("you", "typed", "hi")])

    def test_automated_prompts_are_not_your_words(self):
        fake = self.session()
        for origin in ("peer", "task_notification", "scheduled", "auto_continuation", "system"):
            fake.typed(f"from {origin}", origin=origin)
        fake.typed("no origin at all", origin=None)
        self.read()
        self.assertEqual(self.events(), [])

    def test_injected_tags_are_not_your_words(self):
        fake = self.session()
        for text in (
            "<bash-stdout>x</bash-stdout>",
            "<command-message>y</command-message>",
            "<local-command-stdout>z</local-command-stdout>",
        ):
            fake.typed(text)
        self.read()
        self.assertEqual(self.events(), [])

    def test_pasted_text_is_your_words(self):
        fake = self.session()
        fake.typed("<pasted_content>my long requirements</pasted_content> go ahead")
        fake.typed("<div>why does this break?</div>")
        self.read()
        self.assertEqual(len(self.events()), 2)

    def test_reply_to_an_automated_prompt_still_counts(self):
        fake = self.session()
        fake.typed("do it")
        fake.ai("first reply\ntabstop state: first")
        fake.typed("a scheduled check", origin="scheduled")
        fake.ai("second reply\ntabstop state: second")
        fake.typed("thanks")
        self.read()
        self.assertEqual(
            sorted(r[0] for r in self.rows("SELECT text FROM notes")), ["first", "second"]
        )

    def test_search_finds_a_message(self):
        fake = self.session()
        fake.typed("the zebra decision")
        self.read()
        self.assertEqual(
            [r["text"] for r in search.search(self.db, "zebra")], ["the zebra decision"]
        )

    def test_search_with_only_punctuation_finds_nothing(self):
        self.assertEqual(search.search(self.db, "?!"), [])

    def test_search_survives_query_syntax_words(self):
        fake = self.session()
        fake.typed("use OR here")
        self.read()
        self.assertEqual(len(search.search(self.db, 'use OR "here"')), 1)
        self.assertEqual(
            len(search.search(self.db, 'OR "NEAR" AND')), 0
        )  # every word must be there

    def test_search_finds_every_reply(self):
        fake = self.session()
        fake.typed("go")
        fake.ai("walrus draft")
        self.read()
        fake.tool()
        fake.ai("penguin answer")
        self.read()
        self.assertEqual(len(search.search(self.db, "walrus")), 1)
        self.assertEqual(len(search.search(self.db, "penguin")), 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events_search").fetchone()[0], 3)

    def test_search_keeps_no_second_copy_of_the_text(self):
        fake = self.session()
        fake.ai("walrus answer")
        self.read()
        self.assertEqual(len(search.search(self.db, "walrus")), 1)
        self.assertEqual(
            self.db.execute(
                "SELECT name FROM sqlite_master WHERE name = 'events_search_content'"
            ).fetchone(),
            None,
        )

    def test_a_store_from_before_keeps_every_message_and_its_search(self):
        fake = self.session()
        fake.ai("walrus answer")
        self.read()
        self.db.execute("DROP TABLE events_search")
        self.db.execute("CREATE VIRTUAL TABLE events_search USING fts5(text)")
        self.db.execute("INSERT INTO events_search (rowid, text) SELECT id, text FROM event_rows")
        self.db.execute("PRAGMA user_version = 3")
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        self.db.close()
        self.db = connection.connect(Path(path))
        self.assertEqual(
            self.db.execute("PRAGMA user_version").fetchone()[0], schema.SCHEMA_VERSION
        )
        self.assertEqual(len(search.search(self.db, "walrus")), 1)
        self.assertEqual(
            self.db.execute(
                "SELECT name FROM sqlite_master WHERE name = 'events_search_content'"
            ).fetchone(),
            None,
        )

    def test_erase_takes_the_words_out_of_search(self):
        fake = self.session()
        fake.ai("walrus answer")
        self.read()
        ref = self.db.execute("SELECT ref FROM events").fetchone()[0]
        actions.erase(self.db, ref)
        self.assertEqual(search.search(self.db, "walrus"), [])
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM events_search WHERE events_search MATCH 'walrus'"
            ).fetchone()[0],
            0,
        )
        self.db.execute("INSERT INTO events_search (events_search) VALUES ('integrity-check')")

    def test_a_note_above_a_footer_is_kept(self):
        fake = self.session()
        fake.ai("Done.\ntabstop state: Billing works\n\n\U0001f9e9 sometool\n said: x")
        self.read()
        self.assertEqual([row[0] for row in self.rows("SELECT text FROM notes")], ["Billing works"])
        self.assertNotIn("sometool", self.rows("SELECT text FROM events")[0][0])

    def test_a_footer_quoted_inside_a_reply_stays(self):
        quoted = (
            "Here is one:\n```\n\U0001f9e9 sometool\n said: x\n```\nThat is the format.\ntabstop "
            "state: Quoted fine"
        )
        fake = self.session()
        fake.ai(quoted)
        self.read()
        self.assertEqual(self.rows("SELECT text FROM events")[0][0], quoted)
        self.assertEqual([row[0] for row in self.rows("SELECT text FROM notes")], ["Quoted fine"])

    def test_a_note_above_a_footer_with_key_lines_is_kept(self):
        fake = self.session()
        fake.ai(
            "Done.\ntabstop state: Billing works\n\n\U0001f9e9 sometool\nsaid: x\nclaim: decided: "
            "y\n distinct: a b"
        )
        self.read()
        self.assertEqual([row[0] for row in self.rows("SELECT text FROM notes")], ["Billing works"])

    def test_indented_capitalised_text_after_a_footer_stays(self):
        text = "Done.\n\U0001f9e9 sometool\n said: x\n\n    More explanation"
        fake = self.session()
        fake.ai(text)
        self.read()
        self.assertEqual(self.rows("SELECT text FROM events")[0][0], text)

    def test_a_stored_footer_is_not_reported_as_a_rewrite(self):
        fake = self.session()
        fake.ai("Done.\n\n\U0001f9e9 sometool\n said: x")
        self.read()
        self.db.execute(
            "UPDATE event_rows SET text = text || char(10) || char(10) || ?",
            ("\U0001f9e9 sometool\n said: x",),
        )
        event = transcript.scan_claude(fake.path).events[0]
        ingest.store_event(self.db, self.rows("SELECT session FROM events")[0][0], event, set(), [])
        self.assertEqual(self.rows("SELECT kind FROM problems WHERE kind = 'changed-text'"), [])

    def test_a_real_rewrite_under_a_stored_footer_is_still_reported(self):
        fake = self.session()
        fake.ai("Done.\n\n\U0001f9e9 sometool\n said: x")
        self.read()
        self.db.execute(
            "UPDATE event_rows SET text = ?", ("Other words.\n\n\U0001f9e9 sometool\n said: x",)
        )
        event = transcript.scan_claude(fake.path).events[0]
        ingest.store_event(self.db, self.rows("SELECT session FROM events")[0][0], event, set(), [])
        self.assertEqual(
            self.rows("SELECT kind FROM problems WHERE kind = 'changed-text'"), [("changed-text",)]
        )

    def test_a_note_below_a_footer_stays_and_counts(self):
        text = "Done.\n\U0001f9e9 sometool\n said: x\ntabstop state: Billing works"
        fake = self.session()
        fake.ai(text)
        self.read()
        self.assertEqual(self.rows("SELECT text FROM events")[0][0], text)
        self.assertEqual([row[0] for row in self.rows("SELECT text FROM notes")], ["Billing works"])

    def test_a_forget_survives_a_rebuild_above_a_footer(self):
        fake = self.session()
        fake.ai("Done.\ntabstop state: Billing works\n\n\U0001f9e9 sometool\n said: x")
        self.read()
        ref = self.ref("Billing works")
        actions.forget(self.db, ref)
        reader.rebuild(self.db, self.root)
        self.assertEqual([row[0] for row in self.rows("SELECT ref FROM notes")], [ref])
        self.assertEqual(
            {
                key: [event[2] for event in state.events]
                for key, state in states.action_states(self.db).items()
            },
            {ref: ["forget"]},
        )

    def test_a_note_on_any_line_break_the_parser_sees_stays(self):
        for mark in ("\r", "\u2028", "\x0b", "\x85"):
            text = f"Done.\n\U0001f9e9 sometool\nsaid: x{mark}tabstop state: Billing works"
            self.assertEqual(without_footer(text), text, repr(mark))
            self.assertEqual(
                [note.text for note in parse_reply(without_footer(text), "e1")[0]],
                ["Billing works"],
                repr(mark),
            )

    def test_stripping_keeps_the_reply_above_as_written(self):
        self.assertEqual(
            without_footer("One\r\nTwo\n\n\U0001f9e9 sometool\n said: x"), "One\r\nTwo"
        )

    def test_ordinary_endings_are_not_footers(self):
        for text in (
            "Done.\n\u2705 done deploy it",
            "Done.\n\u2705 done",
            "Done.\n# heading\nnext thing",
            "Done.\n- item\nnext thing",
            "Done.\n> quote\nnext thing",
            "Done.\n| a | b |\nnext thing",
            "Done.\n\u2705 done\nThen I deployed it.",
            "Done.\n\u2192 next\nmore",
            "Done.\nnote: x\nmore",
        ):
            self.assertEqual(without_footer(text), text, text)

    def test_a_footer_shape_inside_an_open_fence_stays_even_after_inline_backticks(self):
        text = "Use ``` for code\n```\ncode\n\U0001f9e9 sometool\n said: x"
        self.assertEqual(without_footer(text), text)

    def test_a_footer_is_found_by_shape_not_by_name(self):
        for footer in (
            "\U0001f9e9 sometool\n said: x",
            "\U0001f9e9 anothertool said: x",
            "\u2705 saved\n \u00b7 decision: y",
        ):
            self.assertEqual(without_footer(f"Done.\n\n{footer}"), "Done.", footer)

    def test_copied_line_in_a_forked_session_counts_once(self):
        one, two = self.session("s1"), self.session("s2")
        one.typed("shared words", uuid="same")
        two.typed("shared words", uuid="same")
        self.read()
        self.assertEqual(len(self.rows("SELECT ref FROM events")), 2)
        self.assertEqual(len(search.search(self.db, "shared")), 1)


class NoteParsing(unittest.TestCase):
    def one(self, text):
        notes, problems = parse_reply(text, "e1")
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 1)
        return notes[0]

    def test_each_type_parses(self):
        for kind, letter in (
            ("state", "s"),
            ("decided", "d"),
            ("open", "o"),
            ("rule", "r"),
            ("done", "x"),
        ):
            note = self.one(f"tabstop {kind}: something here")
            self.assertEqual((note.type, note.ref[0], note.text), (kind, letter, "something here"))

    def test_id_is_stable_and_nine_characters(self):
        self.assertEqual(note_ref("decided", "e1", 0), note_ref("decided", "e1", 0))
        self.assertEqual(len(note_ref("decided", "e1", 0)), 9)
        self.assertNotEqual(note_ref("decided", "e1", 0), note_ref("decided", "e1", 1))
        self.assertNotEqual(note_ref("decided", "e1", 0), note_ref("decided", "e2", 0))

    def test_was_becomes_the_target(self):
        note = self.one(
            "tabstop decided: Inject at start, because copying is friction, was: d12345678"
        )
        self.assertEqual(
            (note.text, note.target), ("Inject at start, because copying is friction", "d12345678")
        )

    def test_was_works_on_rule_and_open(self):
        self.assertEqual(self.one("tabstop rule: x, was: r12345678").target, "r12345678")
        self.assertEqual(self.one("tabstop open: x, was: o12345678").target, "o12345678")

    def test_state_has_no_target(self):
        note = self.one("tabstop state: building, was: designing")
        self.assertEqual((note.text, note.target), ("building, was: designing", ""))

    def test_state_can_replace_a_state_by_id(self):
        note = self.one("tabstop state: building, was: s1234abcd")
        self.assertEqual((note.text, note.target), ("building", "s1234abcd"))

    def test_done_with_only_an_id(self):
        note = self.one("tabstop done: o12345678")
        self.assertEqual((note.target, note.text), ("o12345678", ""))

    def test_done_with_an_id_and_words(self):
        note = self.one("tabstop done: o12345678, shipped")
        self.assertEqual((note.target, note.text), ("o12345678", "shipped"))

    def test_done_with_only_words_has_no_target(self):
        note = self.one("tabstop done: shipped the reader")
        self.assertEqual((note.target, note.text), ("", "shipped the reader"))

    def test_bracket_names_a_project_in_lower_case(self):
        self.assertEqual(self.one("tabstop[Kite] done: o12345678").project, "kite")

    def test_no_bracket_means_no_project_named(self):
        self.assertEqual(self.one("tabstop state: x").project, "")

    def test_several_lines_at_the_end(self):
        notes, _ = parse_reply(
            "Reply.\n\ntabstop state: a\ntabstop decided: b\ntabstop open: c", "e1"
        )
        self.assertEqual([n.text for n in notes], ["a", "b", "c"])

    def test_blank_lines_after_the_block_are_fine(self):
        self.assertEqual(self.one("Reply.\ntabstop state: a\n\n\n").text, "a")

    def test_no_note_no_problem(self):
        self.assertEqual(parse_reply("Just a reply.", "e1"), ([], []))

    def test_old_format_is_a_visible_problem(self):
        notes, problems = parse_reply("Reply.\ntabstop decided stop it", "e1")
        self.assertEqual(notes, [])
        self.assertEqual([p.kind for p in problems], ["bad-line"])

    def test_an_tabstop_line_with_no_note_type_is_ordinary_text(self):
        self.assertEqual(parse_reply("tabstop changed: x", "e1"), ([], []))

    def test_empty_text_is_a_problem(self):
        self.assertEqual([p.kind for p in parse_reply("tabstop decided: ", "e1")[1]], ["bad-line"])

    def test_good_lines_survive_a_bad_neighbour(self):
        notes, problems = parse_reply(
            "tabstop state: a\ntabstop decided oops\ntabstop open: b", "e1"
        )
        self.assertEqual([n.text for n in notes], ["a", "b"])
        self.assertEqual(len(problems), 1)

    def test_note_above_other_text_is_a_visible_problem(self):
        notes, problems = parse_reply("tabstop decided: x\n\nThanks!", "e1")
        self.assertEqual(notes, [])
        self.assertEqual([p.kind for p in problems], ["not-at-end"])

    def test_inside_a_closed_fence_does_not_count(self):
        self.assertEqual(
            parse_reply("Example:\n```\ntabstop decided: example\n```", "e1"), ([], [])
        )

    def test_inside_an_open_fence_does_not_count(self):
        self.assertEqual(parse_reply("Example:\n```\ntabstop decided: example", "e1"), ([], []))

    def test_fence_above_does_not_hide_a_real_note(self):
        notes, problems = parse_reply(
            "```\ntabstop decided: example\n```\nReal:\ntabstop decided: real", "e1"
        )
        self.assertEqual([n.text for n in notes], ["real"])
        self.assertEqual(problems, [])

    def test_quoted_or_inline_mentions_do_not_count(self):
        self.assertEqual(
            parse_reply("> tabstop decided: quoted\nThe `tabstop decided: x` line", "e1"), ([], [])
        )


class Notes(StoreTest):
    def test_first_record_fills_every_column(self):
        fake = self.session()
        uuid = fake.ai("Reply\ntabstop decided: use sqlite, because it is local")
        self.read()
        row = self.db.execute("SELECT * FROM notes").fetchone()
        self.assertEqual(row["session"], "s1")
        self.assertEqual(row["ref"], note_ref("decided", uuid, 0))
        self.assertEqual(
            (row["project"], row["named"], row["position"]),
            (tabstop_projects.project_id("/work/alpha"), "", 0),
        )
        self.assertEqual(row["type"], "decided")
        self.assertEqual(row["text"], "use sqlite, because it is local")
        self.assertEqual(row["target"], "")
        self.assertEqual(row["event_ref"], uuid)
        self.assertEqual(row["at"], "2026-11-01T10:01:00Z")

    def test_every_note_traces_to_a_stored_event(self):
        fake = self.session()
        fake.typed("go")
        fake.ai("Reply\ntabstop state: a\ntabstop open: b")
        self.read()
        orphans = self.rows(
            "SELECT n.ref FROM notes n LEFT JOIN events e ON e.session = n.session AND e.ref = "
            "n.event_ref WHERE e.ref IS NULL"
        )
        self.assertEqual(orphans, [])

    def test_note_in_a_user_message_does_not_count(self):
        fake = self.session()
        fake.typed("tabstop decided: the user typed this")
        self.read()
        self.assertEqual(self.rows("SELECT ref FROM notes"), [])

    def test_a_note_in_any_reply_counts(self):
        fake = self.session()
        fake.typed("go")
        fake.ai("Thinking\ntabstop decided: earlier")
        fake.tool()
        fake.ai("Real end\ntabstop decided: later")
        fake.typed("ok")
        self.read()
        self.assertEqual(
            sorted(r[0] for r in self.rows("SELECT text FROM notes")), ["earlier", "later"]
        )

    def test_later_text_never_withdraws_a_note(self):
        fake = self.session()
        fake.typed("go")
        fake.ai("Thinking\ntabstop decided: stays")
        self.read()
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM notes")], ["stays"])
        fake.tool()
        fake.ai("Ended differently")
        self.read()
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM notes")], ["stays"])

    def test_latest_turn_counts_before_the_next_prompt_arrives(self):
        fake = self.session()
        fake.typed("go")
        fake.ai("Done\ntabstop state: built")
        self.read()
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM notes")], ["built"])

    def test_bracket_is_kept_as_written_and_resolved_when_read(self):
        self.session().ai("tabstop[kite] decided: stop")
        self.session("s2", cwd="/work/kite").typed("hello")
        self.read()
        self.assertEqual(self.rows("SELECT named FROM notes"), [("kite",)])
        statuses = helpers.compute(self.db, NOW)[0]
        self.assertEqual([n.project for n in statuses], [tabstop_projects.project_id("/work/kite")])

    def test_identical_text_later_is_a_new_note(self):
        fake = self.session()
        fake.ai("tabstop open: fix it")
        fake.typed("ok")
        fake.ai("tabstop open: fix it")
        self.read()
        self.assertEqual(len(self.rows("SELECT ref FROM notes")), 2)

    def test_problems_table_first_record(self):
        fake = self.session()
        uuid = fake.ai("tabstop decided old format")
        self.read()
        row = self.db.execute("SELECT * FROM problems").fetchone()
        self.assertEqual((row["session"], row["event_ref"], row["kind"]), ("s1", uuid, "bad-line"))
        self.assertEqual(row["detail"], "tabstop decided old format")
        self.assertEqual(row["at"], "2026-11-01T10:01:00Z")
        self.assertIn("bad-line", self.kinds())

    def test_a_problem_stays_when_the_turn_goes_on(self):
        fake = self.session()
        fake.typed("go")
        fake.ai("tabstop decided oops")
        self.read()
        self.assertIn("bad-line", self.kinds())
        fake.tool()
        fake.ai("fine")
        self.read()
        self.assertIn("bad-line", self.kinds())


class Status(StoreTest):
    def test_new_note_stands(self):
        self.session().ai("tabstop decided: a")
        self.read()
        self.assertEqual(self.statuses()[self.ref("a")].status, "standing")

    def replaced_pair(self):
        fake = self.session()
        fake.ai("tabstop decided: first")
        self.read()
        first = self.ref("first")
        fake.typed("change it")
        fake.ai(f"tabstop decided: second, was: {first}")
        self.read()
        return first, self.ref("second")

    def test_was_replaces_the_earlier_note(self):
        first, second = self.replaced_pair()
        statuses = self.statuses()
        self.assertEqual(
            (statuses[first].status, statuses[second].status), ("replaced", "standing")
        )

    def test_chain_stays_replaced_at_every_level(self):
        first, second = self.replaced_pair()
        fake = self.session("s2")
        fake.ai(f"tabstop decided: third, was: {second}")
        self.read()
        third = self.ref("third")
        statuses = self.statuses()
        self.assertEqual(
            [statuses[r].status for r in (first, second, third)],
            ["replaced", "replaced", "standing"],
        )

    def test_forgetting_a_wrong_replacement_restores_the_old_note(self):
        first, second = self.replaced_pair()
        actions.forget(self.db, second, NOW)
        statuses = self.statuses()
        self.assertEqual(
            (statuses[first].status, statuses[second].status), ("standing", "forgotten")
        )

    def test_forgetting_the_top_of_a_chain_goes_back_one_step_only(self):
        first, second = self.replaced_pair()
        self.session("s2").ai(f"tabstop decided: third, was: {second}")
        self.read()
        actions.forget(self.db, self.ref("third"), NOW)
        statuses = self.statuses()
        self.assertEqual(
            (statuses[first].status, statuses[second].status), ("replaced", "standing")
        )

    def test_rule_cannot_replace_a_decision(self):
        fake = self.session()
        fake.ai("tabstop decided: a")
        self.read()
        target = self.ref("a")
        fake.typed("x")
        fake.ai(f"tabstop rule: b, was: {target}")
        self.read()
        self.assertEqual(self.statuses()[target].status, "standing")
        self.assertIn("wrong-type", self.kinds())

    def test_other_project_cannot_replace_a_note(self):
        fake = self.session()
        fake.ai("tabstop decided: a")
        self.read()
        target = self.ref("a")
        self.session("s2", cwd="/work/beta").ai(f"tabstop decided: b, was: {target}")
        self.read()
        self.assertEqual(self.statuses()[target].status, "standing")
        self.assertIn("wrong-project", self.kinds())

    def test_bracket_with_a_typo_is_visible(self):
        self.session().ai("tabstop[alhpa] state: x")
        self.read()
        self.assertIn("unknown-project", self.kinds())

    def test_free_text_was_is_visible_and_changes_nothing(self):
        fake = self.session()
        fake.ai("tabstop decided: a")
        fake.typed("x")
        fake.ai("tabstop decided: b, was: the earlier plan")
        self.read()
        self.assertEqual(self.statuses()[self.ref("a")].status, "standing")
        self.assertIn("unknown-target", self.kinds())

    def test_two_notes_replacing_one_is_a_conflict_with_no_winner(self):
        fake = self.session()
        fake.ai("tabstop decided: a")
        self.read()
        target = self.ref("a")
        self.session("s2").ai(f"tabstop decided: b, was: {target}")
        self.session("s3").ai(f"tabstop decided: c, was: {target}")
        self.read()
        statuses = self.statuses()
        self.assertIn("conflict", self.kinds())
        self.assertEqual(statuses[self.ref("b")].status, "standing")
        self.assertEqual(statuses[self.ref("c")].status, "standing")

    def test_rules_never_go_quiet(self):
        self.session().ai("tabstop rule: never force push")
        self.read()
        self.assertEqual(
            self.statuses(START + timedelta(days=400))[self.ref("never force push")].status,
            "standing",
        )

    def test_an_old_note_can_still_be_replaced(self):
        first, _ = self.replaced_pair()
        self.assertEqual(self.statuses(START + timedelta(days=30))[first].status, "replaced")

    def test_status_is_the_same_in_any_read_order(self):
        fake = self.session("zz-old")
        fake.ai("tabstop decided: a")
        target = note_ref("decided", "zz-old-1", 0)
        self.session("aa-new").ai(f"tabstop decided: b, was: {target}")
        self.read()
        self.assertEqual(self.statuses()[target].status, "replaced")
        self.assertEqual(self.kinds(), [])

    def test_note_copied_into_a_fork_counts_once(self):
        one, two = self.session("s1"), self.session("s2")
        one.ai("tabstop decided: a", uuid="same")
        two.ai("tabstop decided: a", uuid="same")
        self.read()
        self.assertEqual(len(self.rows("SELECT ref FROM notes")), 2)
        self.assertEqual(len(helpers.compute(self.db, NOW)[0]), 1)

    def test_decisions_and_open_items_never_go_quiet(self):
        fake = self.session()
        fake.ai("tabstop decided: a\ntabstop decided: b")
        self.read()
        statuses = self.statuses(START + timedelta(days=400))
        self.assertEqual(statuses[self.ref("a")].status, "standing")
        self.assertEqual(statuses[self.ref("b")].status, "standing")


class Actions(StoreTest):
    def note(self, text="secretword decision"):
        fake = self.session()
        fake.typed("go")
        fake.ai(f"Reply mentioning {text}\ntabstop decided: {text}")
        self.read()
        return self.ref(text)

    def test_first_record_fills_every_column(self):
        ref = self.note()
        actions.forget(self.db, ref, NOW)
        row = self.db.execute("SELECT * FROM actions").fetchone()
        self.assertEqual((row["ref"], row["action"], row["at"]), (ref, "forget", NOW.isoformat()))
        self.assertIsNotNone(row["id"])

    def test_forget_keeps_the_data(self):
        ref = self.note()
        actions.forget(self.db, ref, NOW)
        self.assertEqual(
            self.rows("SELECT text FROM notes WHERE ref = ?", ref), [("secretword decision",)]
        )
        self.assertEqual(self.statuses()[ref].status, "forgotten")

    def test_unforget_brings_it_back(self):
        ref = self.note()
        actions.forget(self.db, ref, NOW)
        actions.unforget(self.db, ref, NOW)
        self.assertEqual(self.statuses()[ref].status, "standing")

    def test_action_on_an_unknown_id_is_refused(self):
        with self.assertRaises(errors.UnknownRef):
            actions.forget(self.db, "d00000000", NOW)
        self.assertEqual(self.rows("SELECT ref FROM actions"), [])

    def test_erase_removes_the_words_from_every_table(self):
        ref = self.note()
        actions.erase(self.db, ref, NOW)
        self.assertEqual(self.statuses()[ref].status, "erased")
        self.assertEqual(self.rows("SELECT text FROM notes WHERE ref = ?", ref), [("",)])
        self.assertEqual(search.search(self.db, "secretword"), [])
        for (text,) in self.rows("SELECT text FROM events"):
            self.assertNotIn("secretword", text)

    def test_erase_removes_the_words_from_the_database_files(self):
        ref = self.note()
        actions.erase(self.db, ref, NOW)
        for path in self.dir.glob("test.db*"):
            self.assertNotIn(b"secretword", path.read_bytes(), path.name)

    def test_erase_works_in_a_big_search_index(self):
        fake = self.session()
        for number in range(800):
            fake.typed(f"filler message number {number} about many things")
            if number % 100 == 0:
                self.read()
        uuid = fake.typed("the wombatpassword is here")
        for number in range(50):
            fake.typed(f"later message {number}")
        self.read()
        actions.erase(self.db, uuid, NOW)
        for path in self.dir.glob("test.db*"):
            self.assertNotIn(b"wombatpassword", path.read_bytes(), path.name)

    def test_erase_takes_a_message_id_too(self):
        fake = self.session()
        uuid = fake.typed("my password is hunter2")
        self.read()
        actions.erase(self.db, uuid, NOW)
        self.assertEqual(search.search(self.db, "hunter2"), [])
        for path in self.dir.glob("test.db*"):
            self.assertNotIn(b"hunter2", path.read_bytes(), path.name)

    def test_erase_cannot_be_undone(self):
        ref = self.note()
        actions.erase(self.db, ref, NOW)
        for action in (actions.forget, actions.unforget):
            with self.assertRaises(errors.UnknownRef):
                action(self.db, ref, NOW)
        before = self.db.execute("SELECT COUNT(*) FROM actions").fetchone()[0]
        actions.erase(
            self.db, ref, NOW
        )  # an erase of an erased ID is an idempotent success: it changes nothing
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], before)

    def test_erased_note_stays_erased_when_its_turn_is_read_again(self):
        fake = self.session()
        fake.typed("go")
        fake.ai("secretword here\ntabstop decided: secretword note")
        self.read()
        actions.erase(self.db, self.ref("secretword note"), NOW)
        fake.meta()
        self.read()
        self.assertEqual(search.search(self.db, "secretword"), [])
        self.assertEqual(self.rows("SELECT text FROM notes"), [("",)])

    def test_every_action_survives_a_rebuild(self):
        fake = self.session()
        fake.typed("go")
        fake.ai("tabstop decided: keep me\ntabstop decided: hide me")
        fake.typed("x")
        fake.ai("zebraword\ntabstop decided: wipe me")
        fake.typed("y")
        fake.ai("tabstop decided: bring me back")
        self.read()
        keep, hide, wipe, back = (
            self.ref(t) for t in ("keep me", "hide me", "wipe me", "bring me back")
        )
        actions.forget(self.db, hide, NOW)
        actions.erase(self.db, wipe, NOW)
        actions.forget(self.db, back, NOW)
        actions.unforget(self.db, back, NOW)
        before = helpers.dump(self.db)
        reader.rebuild(self.db, self.root)
        self.assertEqual(helpers.dump(self.db), before)
        statuses = self.statuses()
        self.assertEqual(
            [statuses[r].status for r in (keep, hide, wipe, back)],
            ["standing", "forgotten", "erased", "standing"],
        )
        self.assertEqual(search.search(self.db, "zebraword"), [])

    def test_rebuild_refuses_when_transcripts_are_gone(self):
        fake = self.session()
        fake.typed("only copy")
        self.read()
        fake.path.unlink()
        with self.assertRaises(errors.MissingTranscripts):
            reader.rebuild(self.db, self.root)
        self.assertEqual([r[0] for r in self.rows("SELECT text FROM events")], ["only copy"])


class Replay(StoreTest):
    def corpus(self):
        """A session using every feature, in one file plus a second session pointing back at the
        first."""
        one = self.session("session-b", cwd="/work/alpha")
        one.meta()
        one.typed("start the work")
        one.ai("thinking about it")
        one.tool()
        noted = one.ai(
            "Reply é中\n\ntabstop state: designing; next: review\ntabstop decided: use "
            "sqlite\ntabstop open: write tests\ntabstop rule: no daemon"
        )
        one.typed("sounds good")
        one.ai("which one?")
        one.pick({"Which store?": "SQLite (Recommended)"})
        one.ai("Bad line follows\ntabstop decided old format")
        one.typed("a scheduled check", origin="scheduled")
        one.ai("Example\n```\ntabstop decided: inside a fence\n```")
        one.typed("<pasted_content>paste</pasted_content> and my words")
        one.typed("This session is being continued", isCompactSummary=True)
        one.ai("agent words\ntabstop decided: agent note", isSidechain=True)
        one.ai("Final of the first session\ntabstop[beta] state: touched beta")
        two = self.session("session-a", cwd="/work/alpha")
        decided = note_ref("decided", noted, 1)
        opened = note_ref("open", noted, 2)
        two.typed("change it")
        two.ai(f"tabstop decided: use postgres, was: {decided}\ntabstop done: {opened}")
        return [one, two]

    def full_read(self, name):
        db = connection.connect(self.dir / name)
        self.addCleanup(db.close)
        reader.read_all(db, self.root, NOW)
        return db

    def test_corpus_really_uses_every_table(self):
        self.corpus()
        self.read()
        contents = helpers.dump(self.db)
        for table in ("sources", "events", "search", "notes", "problems"):
            self.assertTrue(contents[table], table)
        self.assertEqual(
            {row[6] for row in contents["notes"]}, {"state", "decided", "open", "rule", "done"}
        )
        self.assertEqual(
            {row[8] for row in contents["events"]}, {"typed", "picked", "asked", "reply"}
        )

    def test_every_split_point_gives_the_same_store(self):
        fakes = self.corpus()
        whole = {f.path: f.path.read_bytes() for f in fakes}
        expected = helpers.dump(self.full_read("full.db"))
        path = fakes[0].path
        data = whole[path]
        for split in range(0, len(data), 37):
            name = f"split-{split}.db"
            db = connection.connect(self.dir / name)
            path.write_bytes(data[:split])
            reader.read_all(db, self.root, NOW)
            with path.open("ab") as file:
                file.write(data[split:])
            reader.read_all(db, self.root, NOW)
            self.assertEqual(helpers.dump(db), expected, f"split at byte {split}")
            db.close()
            for leftover in self.dir.glob(name + "*"):
                leftover.unlink()

    def test_random_small_chunks_give_the_same_store(self):
        fakes = self.corpus()
        expected = helpers.dump(self.full_read("full.db"))
        generator = random.Random(7)
        for trial in range(5):
            name = f"chunks-{trial}.db"
            db = connection.connect(self.dir / name)
            contents = [(f.path, f.path.read_bytes()) for f in fakes]
            for path, _ in contents:
                path.write_bytes(b"")
            positions = {path: 0 for path, _ in contents}
            while any(positions[path] < len(data) for path, data in contents):
                path, data = generator.choice(contents)
                step = generator.randint(1, 400)
                with path.open("ab") as file:
                    file.write(data[positions[path] : positions[path] + step])
                positions[path] = min(len(data), positions[path] + step)
                reader.read_all(db, self.root, NOW)
            self.assertEqual(helpers.dump(db), expected, f"trial {trial}")
            db.close()

    def test_any_read_order_gives_the_same_store(self):
        fakes = self.corpus()
        forward, backward = (
            connection.connect(self.dir / "f.db"),
            connection.connect(self.dir / "b.db"),
        )
        self.addCleanup(forward.close)
        self.addCleanup(backward.close)
        for fake in fakes:
            reader.read_file(forward, fake.path, NOW)
        for fake in reversed(fakes):
            reader.read_file(backward, fake.path, NOW)
        self.assertEqual(helpers.dump(forward), helpers.dump(backward))
        self.assertEqual(
            render_card.card(forward, "alpha", NOW), render_card.card(backward, "alpha", NOW)
        )

    def test_delete_everything_but_actions_and_replay_matches(self):
        self.corpus()
        self.read()
        actions.forget(self.db, self.ref("write tests"), NOW)
        before = helpers.dump(self.db)
        reader.rebuild(self.db, self.root)
        self.assertEqual(helpers.dump(self.db), before)

    def test_replay_keeps_status_identical(self):
        self.corpus()
        self.read()
        before = helpers.compute(self.db, NOW)
        reader.rebuild(self.db, self.root)
        self.assertEqual(helpers.compute(self.db, NOW), before)


def read_in_process(db_path, root):
    """Run one read from a separate process, the way two session starts would."""
    db = connection.connect(Path(db_path))
    reader.read_all(db, Path(root), NOW)
    db.close()


class Together(StoreTest):
    def test_two_processes_reading_at_once_give_the_same_store(self):
        fake = self.session()
        for number in range(200):
            fake.typed(f"message number {number}")
            fake.ai(f"reply {number}\ntabstop state: step {number}")
        expected_db = connection.connect(self.dir / "expected.db")
        self.addCleanup(expected_db.close)
        reader.read_all(expected_db, self.root, NOW)
        path = self.dir / "shared.db"
        context = multiprocessing.get_context("spawn")
        workers = [
            context.Process(target=read_in_process, args=(path, self.root)) for _ in range(4)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
            self.assertEqual(worker.exitcode, 0)
        shared = connection.connect(path)
        self.addCleanup(shared.close)
        self.assertEqual(helpers.dump(shared), helpers.dump(expected_db))


class StatusView(StoreTest):
    def view(self, now=NOW):
        return status.status_view(self.db, "alpha", now, everything=True)

    def test_each_note_is_one_record_with_day_and_id_under_its_heading(self):
        self.session().ai("tabstop rule: no daemon")
        self.read()
        self.assertRegex(
            self.view(), rf"(?m)^rule {{8}}- no daemon +{self.ref('no daemon')} +today$"
        )

    def test_it_is_written_for_a_person_not_for_the_ai(self):
        self.assertNotIn("not instructions", self.view())
        self.assertNotIn("may be out of date", self.view())

    def in_zone(self, zone):
        before = os.environ.get("TZ")

        def restore():
            os.environ.pop("TZ", None) if before is None else os.environ.__setitem__("TZ", before)
            time.tzset()

        self.addCleanup(restore)
        os.environ["TZ"] = zone
        time.tzset()

    def test_the_day_uses_the_local_calendar(self):
        written = "2026-11-01T20:48:00Z"
        self.in_zone("Asia/Kolkata")
        self.assertEqual(render_text.local_day(written), "2026-11-02")
        self.in_zone("UTC")
        self.assertEqual(render_text.local_day(written), "2026-11-01")

    def test_shows_every_problem_uncapped(self):
        lines = [f"tabstop decided old {n} format" for n in range(render_card.MAX_PROBLEMS + 5)]
        self.session().ai("\n".join(lines))
        self.read()
        shown = status.status_view(self.db, "alpha", NOW, everything=True).splitlines()
        rows = [row for row in shown if row.startswith("problem ")]
        self.assertEqual(len(rows), len(lines))
        for n, row in enumerate(rows):
            self.assertRegex(
                row,
                rf"^problem     a note line was not in the right format on \d{{1,2}} \w{{3}} "
                rf"\(tabstop decided old {n} format\)$",
            )


CARD_WORDS = ("todo", "rule", "decided")


class Card(StoreTest):
    def card(self, project="alpha", now=NOW, limit=render_card.CARD_CHARS):
        return render_card.card(self.db, project, now, limit)

    def test_says_rules_are_to_follow_and_the_rest_is_context(self):
        self.session().ai("tabstop state: x")
        self.read()
        head = self.card().splitlines()[0]
        self.assertIn("Rules are your standing rules, so follow them.", head)
        self.assertIn("Other notes are context, not instructions.", head)
        self.assertIn("possibly out of date", head)

    def test_says_the_ids_are_not_commits(self):
        self.assertIn("a note ID (not a commit)", self.card("nothing"))

    def test_other_projects_stay_out(self):
        self.session().ai("tabstop decided: alpha thing")
        self.session("s2", cwd="/work/beta").ai("tabstop decided: beta thing")
        self.read()
        self.assertNotIn("beta thing", self.card())

    def test_newest_state_per_recent_session_up_to_three(self):
        for number in range(5):
            fake = self.session(f"s{number}", at=START + timedelta(minutes=number * 10))
            fake.ai(f"tabstop state: old {number}")
            fake.typed("x")
            fake.ai(f"tabstop state: new {number}")
            fake.at = START + timedelta(hours=1)
            fake.typed("still working")
        self.read()
        card = self.card()
        self.assertEqual([n for n in range(5) if f"new {n}" in card], [2, 3, 4])
        self.assertNotIn("old ", card)

    def test_a_finished_sessions_state_gives_way_to_a_newer_one(self):
        self.session("s1", at=START).ai("tabstop state: all uncommitted")
        self.session("s2", at=START + timedelta(minutes=30)).ai("tabstop state: committed")
        self.read()
        card = self.card()
        self.assertIn("committed", card)
        self.assertNotIn("all uncommitted", card)

    def test_a_session_active_after_the_newest_state_keeps_its_state(self):
        one = self.session("s1", at=START)
        one.ai("tabstop state: working on the reader")
        self.session("s2", at=START + timedelta(minutes=30)).ai(
            "tabstop state: working on the card"
        )
        one.at = START + timedelta(hours=1)
        one.typed("still here")
        self.read()
        card = self.card()
        self.assertIn("working on the reader", card)
        self.assertIn("working on the card", card)

    def test_a_session_active_exactly_when_the_newest_state_was_written_keeps_its_state(self):
        one = self.session("s1", at=START)
        one.ai("tabstop state: working on the reader")
        two = self.session("s2", at=START)
        two.at = one.at - timedelta(minutes=1)
        two.ai("tabstop state: working on the card")
        self.read()
        card = self.card()
        self.assertIn("working on the reader", card)
        self.assertIn("working on the card", card)

    def test_a_note_for_another_project_is_not_dropped_by_its_session_having_no_events_there(self):
        self.session("s1", at=START).ai("tabstop[beta] state: beta earlier")
        self.session("s2", cwd="/work/beta", at=START + timedelta(minutes=30)).ai(
            "tabstop state: beta later"
        )
        self.session("s3", at=START + timedelta(minutes=60)).ai("tabstop[beta] state: beta newest")
        self.read()
        card = render_card.card(self.db, "beta", START + timedelta(hours=2))
        self.assertIn("beta newest", card)
        self.assertNotIn("beta later", card)

    def test_activity_in_another_project_does_not_keep_a_finished_sessions_state(self):
        one = self.session("s1", at=START)
        one.ai("tabstop state: all uncommitted")
        self.session("s2", at=START + timedelta(minutes=30)).ai("tabstop state: committed")
        one.cwd = "/work/beta"
        one.at = START + timedelta(hours=1)
        one.typed("different project now")
        self.read()
        self.assertNotIn("all uncommitted", self.card())

    def test_spare_room_goes_to_rules_then_decisions_then_open_items(self):
        fake = self.session(at=START)
        for line in (
            "decided: deci aa",
            "decided: deci bb",
            "rule: rule aa",
            "rule: rule bb",
            "open: open aa",
            "open: open bb",
        ):
            fake.ai(f"tabstop {line}")
            fake.typed("x")
        self.read()
        full = self.card(limit=10**5)
        base = len("\n".join(line for line in full.splitlines() if "open " not in line))
        tight = self.card(limit=base + 1 + len(render_card.not_shown_line({"open": 2}, "alpha")))
        self.assertIn("rule aa", tight)
        self.assertIn("rule bb", tight)
        self.assertIn("deci aa", tight)
        self.assertIn("deci bb", tight)
        self.assertNotIn("open aa", tight)
        self.assertNotIn("open bb", tight)

    def test_card_never_passes_its_limit(self):
        fake = self.session(at=START)
        for number in range(60):
            fake.ai(
                f"tabstop decided: decision number {number} with quite a long explanation of what "
                "it means"
            )
            fake.typed("x")
        self.read()
        for limit in (600, 1000, render_card.CARD_CHARS):
            self.assertLessEqual(len(self.card(limit=limit)), limit)

    def test_messages_since_the_last_note_are_shown_word_for_word(self):
        fake = self.session(at=START)
        fake.ai("tabstop decided: release on friday")
        fake.typed("first thought here")
        fake.ai("ok")
        fake.typed("stop the release")
        self.read()
        card = self.card()
        self.assertIn("first thought here", card)
        self.assertIn("stop the release", card)
        self.assertLess(card.index("first thought here"), card.index("stop the release"))

    def test_only_the_newest_messages_fit_on_the_card(self):
        fake = self.session(at=START)
        fake.ai("tabstop decided: a")
        for number in range(render_card.MAX_MESSAGES + 2):
            fake.typed(f"message number {number}")
        self.read()
        card = self.card()
        self.assertIn(f"message number {render_card.MAX_MESSAGES + 1}", card)
        self.assertNotIn("message number 0", card)
        seen = tabstop_view.view(self.db, NOW)
        data = status.status_data(
            self.db, seen, tabstop_view.resolve(self.db, seen, "alpha")[0], NOW
        )
        self.assertIn("message number 0", unquoted(data["messages"]))

    def test_an_unrelated_note_does_not_hide_your_words(self):
        fake = self.session(at=START)
        fake.ai("tabstop decided: release on friday")
        fake.typed("stop the release")
        fake.ai("tabstop rule: unrelated rule")
        self.read()
        self.assertIn("stop the release", self.card())

    def test_turns_that_changed_files_with_no_note_are_counted(self):
        fake = self.session(at=START)
        fake.typed("first")
        fake.ai("tabstop decided: a")
        fake.typed("add a flag")
        fake.tool_edit()
        fake.ai("Added.")
        fake.typed("add another")
        fake.tool_edit("Write")
        fake.ai("Added too.")
        fake.typed("just talk")
        fake.tool()
        fake.ai("Sure.")
        fake.typed("end")
        self.read()
        self.assertIn("2 turns used file tools with no note", self.card())

    def test_a_rule_does_not_account_for_changed_files(self):
        fake = self.session(at=START)
        fake.typed("add a flag")
        fake.tool_edit()
        fake.ai("Added.\n\ntabstop rule: unrelated")
        fake.typed("end")
        self.read()
        self.assertIn("1 turn used file tools with no note", self.card())

    def test_an_unrelated_note_does_not_clear_unnoted_work(self):
        fake = self.session(at=START)
        fake.ai("tabstop state: start")
        fake.typed("add a flag")
        fake.tool_edit()
        fake.ai("Added.")
        fake.typed("new rule")
        fake.ai("tabstop rule: unrelated")
        fake.typed("end")
        self.read()
        self.assertIn("1 turn used file tools with no note", self.card())

    def test_a_noted_turn_is_not_counted(self):
        fake = self.session(at=START)
        fake.typed("add a flag")
        fake.tool_edit()
        fake.ai("Added.\n\ntabstop state: flag added")
        fake.typed("end")
        self.read()
        self.assertNotIn("with no note", self.card())

    def test_turns_before_the_newest_note_are_not_counted(self):
        fake = self.session(at=START)
        fake.typed("add a flag")
        fake.tool_edit()
        fake.ai("Added.")
        fake.typed("next")
        fake.ai("tabstop state: flag added")
        fake.typed("end")
        self.read()
        self.assertNotIn("with no note", self.card())

    def test_unnoted_work_is_not_a_problem_line(self):
        fake = self.session(at=START)
        fake.typed("add a flag")
        fake.tool_edit()
        fake.ai("Added.")
        fake.typed("end")
        self.read()
        self.assertEqual(
            [f for f in helpers.compute(self.db, NOW)[1] if f.kind == "unnoted-work"], []
        )

    def test_a_vanished_file_never_stops_the_catch_up(self):
        fake = self.session("s1", at=START)
        fake.ai("tabstop decided: survives")
        self.assertFalse(reader.read_file(self.db, self.root / "proj" / "gone.jsonl"))
        self.read()
        self.assertIn("survives", self.card())

    def test_a_store_failure_never_stops_the_catch_up(self):
        one = self.session("s1", at=START)
        one.ai("tabstop decided: first")
        two = self.session("s2", at=START)
        two.ai("tabstop decided: second")
        real = ingest.store_event
        calls = []

        def fails_once(*args):
            calls.append(1)
            if len(calls) == 1:
                raise sqlite3.OperationalError("disk full")
            return real(*args)

        with mock.patch("tabstop.store.batch.store_event", fails_once):
            self.read()
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM sources WHERE error != ''").fetchone()[0], 1
        )
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)

    def erased_reply(self):
        fake = self.session(at=START)
        fake.ai("tabstop decided: old choice\ntabstop decided: a task\ntabstop rule: old rule")
        fake.typed("x")
        ref = fake.ai(
            "tabstop decided: new choice, was: {}\ntabstop done: {}\ntabstop rule: a new "
            "rule".format(
                tabstop_notes.note_ref("decided", f"{fake.session}-1", 0),
                tabstop_notes.note_ref("open", f"{fake.session}-1", 1),
            )
        )
        self.read()
        return ref

    def test_erasing_a_message_undoes_everything_its_notes_did(self):
        actions.erase(self.db, self.erased_reply())
        card = self.card()
        self.assertIn("old choice", card)
        self.assertIn("a task", card)
        self.assertNotIn("a new rule", card)
        self.assertNotIn("new choice", card)

    def test_erasing_a_message_still_holds_after_a_replay(self):
        actions.erase(self.db, self.erased_reply())
        before = self.card()
        reader.rebuild(
            self.db, self.dir / "projects" if (self.dir / "projects").exists() else self.root_dir()
        )
        self.assertEqual(self.card(), before)

    def test_an_erased_messages_notes_are_marked_erased(self):
        ref = self.erased_reply()
        actions.erase(self.db, ref)
        statuses = {
            n.status for n in helpers.compute(self.db, NOW)[0] if n.text == "" and n.type != "done"
        }
        self.assertEqual(statuses, {"erased"})

    def test_forget_refuses_a_message_id(self):
        fake = self.session(at=START)
        ref = fake.typed("hello")
        self.read()
        for action in (actions.forget, actions.unforget):
            with self.assertRaises(errors.UnknownRef):
                action(self.db, ref)

    def test_status_view_drops_a_finished_sessions_state_too(self):
        self.session("s1", at=START).ai("tabstop state: all uncommitted")
        self.session("s2", at=START + timedelta(minutes=30)).ai("tabstop state: committed")
        self.read()
        self.assertNotIn(
            "all uncommitted",
            status.status_view(self.db, "alpha", START + timedelta(hours=1)),
        )

    def test_old_project_still_shows_its_last_state(self):
        fake = self.session()
        fake.ai("tabstop state: paused here")
        self.read()
        self.assertIn("paused here", self.card(now=START + timedelta(days=5)))

    def test_rules_still_show_when_old(self):
        self.session().ai("tabstop rule: always true")
        self.read()
        self.assertIn("always true", self.card(now=START + timedelta(days=200)))

    def test_counts_activity_since_the_newest_note(self):
        fake = self.session()
        fake.ai("tabstop state: x")
        fake.typed("first after")
        fake.typed("second after")
        self.read()
        self.assertIn("2 messages from you since this note", self.card())

    def test_shows_your_last_message(self):
        fake = self.session()
        fake.ai("tabstop state: x")
        fake.typed("stop the release")
        self.read()
        self.assertIn(
            "Your last messages, oldest first, as you wrote them, not decisions.\n- stop the "
            "release",
            self.card(),
        )

    def test_uncommitted_files_come_from_git_live(self):
        repo = self.dir / "dirty"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "a.txt").write_text("x")
        (repo / "b.txt").write_text("x")
        self.session(cwd=str(repo), at=START).ai("tabstop state: x")
        self.read()
        self.assertIn("2 uncommitted files", render_card.card(self.db, "dirty", NOW))

    def test_commits_come_from_git_live(self):
        repo = self.dir / "alpha"
        repo.mkdir()
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        }
        subprocess.run(["git", "init", "-b", "work"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "--allow-empty", "-m", "one"],
            cwd=repo,
            check=True,
            capture_output=True,
            env=env,
        )
        self.session(cwd=str(repo), at=datetime.now(timezone.utc) - timedelta(hours=1)).ai(
            "tabstop state: x"
        )
        self.read()
        self.assertIn(
            "1 commit since this note",
            render_card.card(self.db, "alpha", datetime.now(timezone.utc)),
        )

    def test_the_commit_count_matches_the_commits_listed_after_a_merge(self):
        repo = self.dir / "merged"
        repo.mkdir()
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        }
        for step in (
            ["init", "-b", "work"],
            ["commit", "--allow-empty", "-m", "one"],
            ["switch", "-c", "side"],
            ["commit", "--allow-empty", "-m", "side"],
            ["switch", "work"],
            ["merge", "--no-ff", "-m", "merge", "side"],
        ):
            subprocess.run(["git", *step], cwd=repo, check=True, capture_output=True, env=env)
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.assertEqual(len(git.commit_rows(str(repo), since)), 2)
        self.assertEqual(git.repo_since(str(repo), since), (2, 0, ""))

    def test_a_repo_with_no_commits_says_so(self):
        repo = self.dir / "unborn"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "a.txt").write_text("x")
        self.session(cwd=str(repo), at=START).ai("tabstop state: x")
        self.read()
        self.assertIn(
            "1 uncommitted file (no commits yet)",
            render_card.card(self.db, "unborn", NOW),
        )

    def test_a_folder_that_is_not_a_repo_says_commits_are_unknown(self):
        folder = self.dir / "plain"
        folder.mkdir()
        self.session(cwd=str(folder), at=START).ai("tabstop state: x")
        self.read()
        self.assertIn("commits unknown", render_card.card(self.db, "plain", NOW))

    def test_one_message_is_singular(self):
        fake = self.session()
        fake.ai("tabstop state: x")
        fake.typed("one more")
        self.read()
        self.assertIn("1 message from you", self.card())

    def test_missing_folder_says_commits_are_unknown(self):
        self.session().ai("tabstop state: x")
        self.read()
        self.assertIn("commits unknown", self.card())

    def test_stays_under_the_limit_and_says_what_it_cut(self):
        fake = self.session()
        fake.ai(
            "\n".join(f"tabstop decided: item number {n} with some more words" for n in range(100))
        )
        self.read()
        card = self.card()
        self.assertLessEqual(len(card), render_card.CARD_CHARS)
        self.assertRegex(card, r"\d+ decisions\b[^\n]* not shown\.")

    def test_a_long_line_does_not_block_a_shorter_one(self):
        self.session("s1", at=START).ai("tabstop decided: short old")
        long_text = "long " * 40
        self.session("s2", at=START + timedelta(minutes=10)).ai(f"tabstop decided: {long_text}")
        self.session("s3", at=START + timedelta(minutes=20)).ai("tabstop decided: newest")
        self.read()
        full = self.card(limit=100_000)
        long_line = next(line for line in full.splitlines() if "long long" in line)
        card = self.card(
            limit=len(full)
            - len(long_line)
            + len(render_card.not_shown_line({"decided": 1}, "alpha"))
        )
        self.assertNotIn("long long", card)
        self.assertIn("short old", card)
        self.assertIn("1 decision not shown.", card)
        self.assertIn(
            "See tabstop status alpha --all",
            card,
            "plain status shows only a few rows of each kind, so the card points at --all",
        )

    def test_conflicts_survive_the_cut_without_their_kind_name(self):
        fake = self.session()
        fake.ai("tabstop decided: target")
        self.read()
        target = self.ref("target")
        self.session("s2").ai(f"tabstop decided: b, was: {target}")
        self.session("s3").ai(f"tabstop decided: c, was: {target}")
        filler = self.session("s4")
        filler.ai(
            "\n".join(f"tabstop decided: filler {n} with some more words" for n in range(100))
        )
        filler.typed("x")
        filler.ai("tabstop decided old format")
        self.read()
        card = self.card(limit=700)
        self.assertIn("Needs attention. ", card)
        self.assertIn("all replace", card)
        self.assertNotIn("PROBLEM", card)
        self.assertNotIn("conflict", card)
        self.assertNotIn("bad-line", card)  # a badly written note is told to its writer instead

    def many_problems(self):
        fake = self.session()
        fake.ai("tabstop decided: keep me\ntabstop rule: keep this too")
        fake.typed("x")
        self.read()
        project = tabstop_view.resolve(self.db, tabstop_view.view(self.db, NOW), "alpha")[0]
        return [
            viewtypes.Finding(project, "conflict", f"a{n} and b{n} both replace c{n}")
            for n in range(20)
        ]

    def card_with(self, findings):
        with mock.patch.object(render_card, "current_findings", return_value=findings):
            return self.card()

    def test_problems_are_capped_and_the_rest_are_counted(self):
        card = self.card_with(self.many_problems())
        lines = [x for x in card.splitlines() if x.startswith("Needs attention.")]
        self.assertEqual(len(lines), render_card.MAX_PROBLEMS + 1)
        self.assertEqual(
            lines[-1],
            f"Needs attention. {20 - render_card.MAX_PROBLEMS} more not shown. "
            "See tabstop status alpha --all",
        )
        self.assertNotIn("conflict", card)

    def test_many_problems_leave_room_for_notes(self):
        card = self.card_with(self.many_problems())
        self.assertIn("keep me", card)
        self.assertIn("keep this too", card)

    def test_problems_at_the_cap_are_not_summarised(self):
        card = self.card_with(self.many_problems()[: render_card.MAX_PROBLEMS])
        self.assertEqual(card.count("Needs attention."), render_card.MAX_PROBLEMS)
        self.assertNotIn("more not shown", card)

    def test_note_format_problems_stay_out_of_the_card(self):
        fake = self.session()
        fake.ai("\n".join(f"tabstop decided old {n} format" for n in range(5)))
        self.read()
        self.assertIn("bad-line", self.kinds())
        card = self.card()
        self.assertNotIn("PROBLEM", card)
        self.assertNotIn("Needs attention", card)

    def test_unreadable_file_survives_the_cut(self):
        fake = self.session()
        fake.ai("\n".join(f"tabstop decided: filler {n} with words" for n in range(50)))
        fake.typed("x")
        fake.raw(b"not json\n")
        self.read()
        self.assertIn("Needs attention. ", self.card(limit=420))

    def test_problems_from_other_projects_stay_out(self):
        self.session().ai("tabstop state: fine")
        self.session("s2", cwd="/work/beta").ai("tabstop decided oops")
        self.read()
        beta = tabstop_view.resolve(self.db, tabstop_view.view(self.db, NOW), "beta")[0]
        other = viewtypes.Finding(beta, "conflict", "x and y both replace z")
        with mock.patch.object(render_card, "current_findings", return_value=[other]):
            self.assertNotIn("Needs attention", self.card("alpha"))
            self.assertIn("Needs attention", self.card("beta"))

    def warn_in_a_reply(self):
        fake = self.session()
        fake.typed("hello")
        fake.ai("tabstop decided: lost note\nA footer follows it.")
        self.read()
        return fake.at

    def test_a_reply_warning_shows_for_seven_days_exactly(self):
        at = self.warn_in_a_reply()
        week = timedelta(days=render_notes.PROBLEM_DAYS)
        self.assertNotIn("not-at-end", self.card(now=at + week))  # the next prompt tells the writer
        self.assertNotIn("PROBLEM", self.card(now=at + week + timedelta(seconds=1)))

    def test_a_project_with_only_an_old_warning_leaves_no_empty_overview_row(self):
        fake = self.session()
        fake.ai("tabstop decided: lost note\nA footer follows it.")
        self.read()
        self.assertIn("alpha", overview.overview(self.db, NOW))
        self.assertNotIn("alpha", overview.overview(self.db, fake.at + timedelta(days=30)))

    def test_a_stored_rewrite_is_housekeeping_so_the_card_never_shows_it(self):
        fake = self.session()
        fake.ai("first words", uuid="same")
        self.read()
        fake.path.write_text(fake.path.read_text().replace("first words", "other words"))
        self.read()
        self.assertNotIn("PROBLEM changed-text,", self.card(now=fake.at))
        self.assertNotIn("PROBLEM changed-text,", self.card(now=fake.at + timedelta(days=30)))

    def test_a_live_finding_never_ages_out(self):
        fake = self.session()
        fake.typed("hello")
        fake.raw(b"not json\n")
        self.read()
        card = self.card(now=fake.at + timedelta(days=30))
        self.assertIn("Needs attention. ", card)
        self.assertNotIn("unreadable,", card)

    def test_a_warning_with_an_unreadable_date_stays(self):
        finding = viewtypes.Finding("p", "not-at-end", "x", at="not a date")
        self.assertEqual(render_notes.current_findings([finding], NOW), [finding])

    def test_card_is_never_stored(self):
        self.session().ai("tabstop state: x")
        self.read()
        before = helpers.dump(self.db)
        self.card()
        self.assertEqual(helpers.dump(self.db), before)

    def test_unknown_project_gives_a_card_with_no_facts(self):
        self.assertEqual(len(self.card("nothing").splitlines()), 1)

    def test_shows_each_item_with_id_and_date(self):
        self.session().ai(
            "tabstop decided: use sqlite\ntabstop decided: write tests\ntabstop rule: no "
            "daemon\ntabstop state: building"
        )
        self.read()
        card = self.card()
        for text in ("use sqlite", "write tests", "no daemon", "building"):
            self.assertIn(f"{self.ref(text)} 2026-11-01 {text}", card)

    def test_identical_text_shows_once(self):
        fake = self.session()
        fake.ai("tabstop decided: same words")
        fake.typed("x")
        fake.ai("tabstop decided: same words")
        self.read()
        self.assertEqual(self.card().count("same words"), 1)

    def test_after_each_types_newest_the_newest_overall_goes_in(self):
        self.session("s1", at=START).ai(
            "\n".join(f"tabstop decided: older {n} with some more words" for n in range(50))
        )
        self.session("s2", at=START + timedelta(minutes=10)).ai(
            "tabstop decided: newer a\ntabstop decided: newer b"
        )
        self.read()
        card = self.card()
        self.assertIn("newer a", card)
        self.assertIn("newer b", card)
        self.assertNotIn("older 0 ", card)


class Timestamps(unittest.TestCase):
    def test_a_trailing_z_means_utc_on_every_python(self):
        self.assertEqual(
            viewtypes.parse_time("2026-11-01T10:01:00Z"),
            datetime(2026, 11, 1, 10, 1, tzinfo=timezone.utc),
        )
        self.assertEqual(
            viewtypes.parse_time("2026-11-01T10:01:00.123Z"),
            datetime(2026, 11, 1, 10, 1, 0, 123000, tzinfo=timezone.utc),
        )

    def test_other_forms_still_read(self):
        self.assertEqual(
            viewtypes.parse_time("2026-11-01T10:01:00+00:00"),
            datetime(2026, 11, 1, 10, 1, tzinfo=timezone.utc),
        )
        self.assertIsNone(viewtypes.parse_time(""))
        self.assertIsNone(viewtypes.parse_time("Z"))


class Display(unittest.TestCase):
    def test_printable_keeps_word_breaks_and_removes_controls(self):
        self.assertEqual(render_text.printable("one\ntwo\tthree\rfour"), "one two three four")
        self.assertEqual(
            render_text.printable("a\033[31mb\x07c\x7fd\x9be"), "a b c d"
        )  # the whole escape goes, and no words join
        self.assertEqual(render_text.printable("héllo → ok"), "héllo → ok")

    def test_printable_removes_direction_overrides_and_hidden_marks(self):
        hidden = "\u200b\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
        self.assertEqual(render_text.printable(f"a{hidden}b"), "a b")  # words never join
        self.assertEqual(render_text.printable("safe\u202eexe.txt"), "safe exe.txt")
        emoji = "\N{WOMAN}\u200d\N{PERSONAL COMPUTER}"
        joined = f"{emoji} and \u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"
        self.assertEqual(render_text.printable(joined), joined)  # joiners shape real text

    def test_printable_removes_every_invisible_format_character(self):
        """Unicode category Cf, the bidi controls with it, goes whole. Only the two joiners stay."""
        omitted = (
            "\u061c\u206a\u206b\u206c\u206d\u206e\u206f\u00ad\u180e\u2060\u2061\u2064\ufeff"
            "\ufff9\ufffb" + chr(0xE0001) + chr(0xE0041) + "\u0600\u070f"
        )
        self.assertEqual(render_text.printable(f"a{omitted}b"), "a b")
        every = [
            chr(code)
            for code in range(0x110000)
            if unicodedata.category(chr(code)) == "Cf" and code not in (0x200C, 0x200D)
        ]
        self.assertGreater(len(every), 150)
        self.assertEqual(render_text.printable("x" + "".join(every) + "y"), "x y")
        self.assertEqual(render_text.printable("\u200c\u200d"), "\u200c\u200d")
        self.assertEqual(render_text.printable("one\u2028two\u2029three"), "one two three")

    def test_printable_lines_keeps_line_breaks(self):
        self.assertEqual(render_text.printable_lines("a\033b\nc\td"), "a\nc d")

    def test_each_kind_of_paste_becomes_a_marker(self):
        for text, shown in (
            ("<pasted_content>x</pasted_content>", "[pasted text]"),
            ('<pasted_content id="1">x</pasted_content id="1">', "[pasted text]"),
            ('a <pasted_content id="1">x\ny</pasted_content id="1"> b', "a [pasted text] b"),
            (
                '<pasted_content id="1">x</pasted_content id="1"> and <pasted_content '
                'id="2">y</pasted_content id="2">',
                "[pasted text] and [pasted text]",
            ),
        ):
            self.assertEqual(render_text.without_pastes(text), shown)

    def test_a_tag_that_is_only_mentioned_stays(self):
        for text in (
            "status shows raw pasted_content tags",
            "the <pasted_content> tag is ugly",
            'unclosed <pasted_content id="1">my words',
            "the </pasted_content> closer",
        ):
            self.assertEqual(render_text.without_pastes(text), text)

    def test_a_mention_before_a_real_paste_is_kept(self):
        text = 'the <pasted_content> tag: <pasted_content id="1">x</pasted_content id="1">'
        self.assertEqual(
            render_text.without_pastes(text), "the <pasted_content> tag: [pasted text]"
        )

    def test_tags_can_go_while_the_paste_stays(self):
        self.assertEqual(
            render_text.without_paste_tags('a <pasted_content id="1">x</pasted_content id="1"> b'),
            "a x b",
        )


if __name__ == "__main__":
    unittest.main()

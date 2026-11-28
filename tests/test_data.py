"""The audit's data problems: lost mid-turn messages, script prompts, tool footers, copied lines,
the repair of old stores."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tabstop.ingest.repair as tabstop_repair
from fake import START
from tabstop.core.notes import parse_reply
from tabstop.ingest.transcript import without_footer
from tabstop.render import git, messages
from tabstop.store import connection, reader, refs, schema, search
from test_store import NOW, StoreTest

FOOTER = (
    "\n\n\U0001f9e0 sidekick\n- said: — → did the work\n- work: 0046 | done: green | next: push"
)


def unquoted(lines):
    """Quoted messages without the ID each one names after it."""
    import re

    return [re.sub(r" \([^ ()]+\)$", "", line) for line in lines]


class QueuedTest(StoreTest):
    def test_a_message_typed_while_claude_works_is_stored_once_as_typed(self):
        s = self.session()
        s.typed("first")
        s.ai("working")
        queued = s.queued("nuon?")
        s.queued("ignore me", kind="peer")
        s.queued("<task-notification>x</task-notification>", kind="task-notification")
        s.queued(
            [
                {"type": "text", "text": 'from blocks\n<pasted_content id="a">p</pasted_content>'},
                {"type": "image"},
            ]
        )
        s.queued("nuon?", uuid=queued)  # the same line written again
        self.read()
        self.read()
        rows = self.rows(
            "SELECT who, how, text, ref FROM events WHERE text LIKE '%nuon?%' OR text LIKE 'from "
            "blocks%'"
        )
        self.assertEqual(
            [r[:3] for r in rows],
            [
                ("you", "typed", "nuon?"),
                ("you", "typed", 'from blocks\n<pasted_content id="a">p</pasted_content>'),
            ],
        )
        self.assertEqual(rows[0][3], queued)
        self.assertEqual(
            self.rows(
                "SELECT COUNT(*) FROM events WHERE text LIKE '%task-notification%' OR text = "
                "'ignore me'"
            ),
            [(0,)],
        )

    def test_queued_messages_do_not_move_any_turn(self):
        plain = self.session("plain")
        plain.typed("one")
        plain.ai("a")
        plain.typed("two")
        plain.ai("b")
        mixed = self.session("mixed")
        mixed.typed("one")
        mixed.queued("mid")
        mixed.ai("a")
        mixed.queued("mid2")
        mixed.typed("two")
        mixed.ai("b")
        self.read()

        def turns(name):
            return [
                r[0]
                for r in self.rows(
                    "SELECT turn FROM events WHERE session = ? AND text IN ('one','a','two','b') "
                    "ORDER BY byte",
                    name,
                )
            ]

        self.assertEqual(turns("plain"), turns("mixed"))


class ScriptTest(StoreTest):
    def test_script_prompts_are_stored_labelled_and_stay_out_of_your_messages(self):
        s = self.session()
        s.typed("a real question")
        s.typed("summarise this file", origin="sdk")
        t = self.session("tmp", cwd="/tmp/tabstop-own-call", folder="tmpfolder")
        t.typed("tabstop's own call", origin="sdk")
        self.read()
        self.assertEqual(
            self.rows("SELECT who, how FROM events WHERE text = 'summarise this file'"),
            [("you", "script")],
        )
        self.assertEqual(
            self.rows('SELECT COUNT(*) FROM event_rows WHERE text = "tabstop\'s own call"'), [(0,)]
        )
        project = self.rows("SELECT project FROM events WHERE how = 'typed'")[0][0]
        self.assertEqual(refs.last_typed(self.db, project), "a real question")
        self.assertEqual(
            unquoted(messages.recent_messages(self.db, project, 5)), ["a real question"]
        )


class FooterTest(unittest.TestCase):
    def test_the_bullet_form_receipt_is_a_footer_and_notes_stay(self):
        self.assertEqual(without_footer("Done." + FOOTER), "Done.")
        with_note = "Done.\ntabstop state: shipped" + FOOTER
        self.assertEqual(without_footer(with_note), "Done.\ntabstop state: shipped")
        self.assertEqual(len(parse_reply(without_footer(with_note), "r")[0]), 1)

    def test_a_note_line_under_a_head_is_never_removed(self):
        text = "Done.\n\U0001f9e0 sidekick\n- said: x\ntabstop state: shipped"
        self.assertEqual(without_footer(text), text)
        plain = "List:\n- said: the user, not a footer"
        self.assertEqual(without_footer(plain), plain)


class CopiedLinesTest(StoreTest):
    def test_a_resumed_session_copying_lines_is_shown_once_and_a_repeat_by_the_person_stays(self):
        a = self.session("a")
        a.typed("hello there", uuid="same-1")
        b = self.session("b", at=START + timedelta(days=1))
        b.typed("hello there", uuid="same-1")  # a resumed session copies the line with its id
        b.typed("hello there")  # the person says it again: a different ref, kept
        self.read()
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM event_rows WHERE ref = 'same-1'"), [(2,)]
        )  # both stored, each with its source link
        self.assertEqual(
            [r.keys() and r["ref"] for r in search.search(self.db, "hello")].count("same-1"), 1
        )
        project = self.rows("SELECT project FROM events LIMIT 1")[0][0]
        self.assertEqual(
            unquoted(messages.recent_messages(self.db, project, 5)).count("hello there"), 2
        )


class RepairTest(StoreTest):
    def old_store(self):
        """Make the store look like one read by the older Tabstop: the new rows missing, a footer
        left on a reply."""
        s = self.session()
        s.typed("q1")
        s.ai("mid work")
        s.queued("typed while working")
        s.typed("from a script", origin="sdk")
        s.ai("Answer." + FOOTER, uuid="reply-1")
        self.read()
        self.db.execute(
            "DELETE FROM events_search WHERE rowid IN (SELECT id FROM event_rows WHERE how = "
            "'script' OR text = 'typed while working')"
        )
        self.db.execute(
            "DELETE FROM event_rows WHERE how = 'script' OR text = 'typed while working'"
        )
        old = "Answer." + FOOTER
        self.db.execute(
            "INSERT INTO events_search (events_search, rowid, text) SELECT 'delete', id, text "
            "FROM event_rows WHERE ref = 'reply-1'"
        )
        self.db.execute("UPDATE event_rows SET text = ? WHERE ref = 'reply-1'", (old,))
        self.db.execute(
            "INSERT INTO events_search (rowid, text) SELECT id, text FROM event_rows WHERE ref = "
            "'reply-1'"
        )
        self.db.execute("DELETE FROM meta WHERE key LIKE 'repair_6' OR key LIKE 'r6:%'")

    def test_repair_adds_strips_marks_done_and_is_idempotent(self):
        self.old_store()
        before = self.rows(
            "SELECT ref, turn, text FROM event_rows WHERE how IN ('typed', 'reply') AND ref != "
            "'reply-1' ORDER BY ref"
        )
        tabstop_repair.run(self.db)
        self.assertEqual(
            self.rows(
                "SELECT how FROM event_rows WHERE text IN ('from a script', 'typed while "
                "working') ORDER BY how"
            ),
            [("script",), ("typed",)],
        )
        self.assertEqual(
            self.rows("SELECT text FROM event_rows WHERE ref = 'reply-1'"), [("Answer.",)]
        )
        self.assertEqual(
            self.rows("SELECT ref FROM events WHERE ref = 'reply-1' AND text LIKE '%sidekick%'"), []
        )
        self.assertEqual(len(search.search(self.db, "sidekick")), 0)
        self.assertEqual(
            before,
            self.rows(
                "SELECT ref, turn, text FROM event_rows WHERE how IN ('typed', 'reply') AND ref "
                "!= 'reply-1' AND ref IN ({}) ORDER BY ref".format(
                    ",".join(f"'{r[0]}'" for r in before)
                )
            ),
        )
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_6'"), [(1,)])
        snapshot = self.rows("SELECT id, ref, text FROM event_rows ORDER BY id")
        self.db.execute("DELETE FROM meta WHERE key = 'repair_6'")
        tabstop_repair.run(self.db)  # run again, even after the mark is lost
        self.assertEqual(snapshot, self.rows("SELECT id, ref, text FROM event_rows ORDER BY id"))

    def test_repair_honours_erased_and_ignored_and_never_deletes(self):
        self.old_store()
        # erase the queued line's ref: it may come back as a row, but with no text
        line = next(
            json.loads(entry)
            for entry in (self.root / "proj" / "s1.jsonl").read_text().splitlines()
            if '"queued_command"' in entry
        )
        self.db.execute(
            "INSERT INTO actions (ref, at, action) VALUES (?, '2026-11-01', 'erase')",
            (line["uuid"],),
        )
        count = self.rows("SELECT COUNT(*) FROM event_rows")[0][0]
        tabstop_repair.run(self.db)
        self.assertEqual(
            self.rows("SELECT text FROM event_rows WHERE ref = ?", line["uuid"]), [("",)]
        )
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM event_rows WHERE text = 'typed while working'"), [(0,)]
        )
        self.assertGreaterEqual(self.rows("SELECT COUNT(*) FROM event_rows")[0][0], count)

    def test_a_bad_line_appended_later_does_not_block_the_repair_of_the_prefix(self):
        self.old_store()
        self.session().raw(b"this is not json\n")
        self.db.execute("UPDATE sources SET error = 'line at byte 1 is not valid JSON'")
        tabstop_repair.run(self.db)
        self.assertEqual(
            self.rows(
                "SELECT how FROM event_rows WHERE text IN ('from a script', 'typed while "
                "working') ORDER BY how"
            ),
            [("script",), ("typed",)],
        )
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_6'"), [(1,)])

    def test_an_unreadable_prefix_leaves_the_repair_unfinished(self):
        self.old_store()
        path = self.root / "proj" / "s1.jsonl"
        data = path.read_bytes()
        path.write_bytes(b"garbage\n" + data[data.index(b"\n") + 1 :])
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_6'"), [])

    def test_a_source_error_does_not_hide_an_unreadable_prefix(self):
        self.old_store()
        path = self.root / "proj" / "s1.jsonl"
        data = path.read_bytes()
        path.write_bytes(b"garbage\n" + data[data.index(b"\n") + 1 :])
        self.db.execute("UPDATE sources SET error = 'line at byte 9999 is not valid JSON'")
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_6'"), [])

    def test_a_truncated_prefix_leaves_the_repair_unfinished(self):
        self.old_store()
        path = self.root / "proj" / "s1.jsonl"
        path.write_bytes(path.read_bytes()[:-200])
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_6'"), [])

    def test_a_store_at_schema_5_is_upgraded_without_losing_a_row(self):
        path = self.dir / "old.db"
        db = connection.connect(path)
        s = self.session("o")
        s.typed("keep me")
        s.ai("fine")
        reader.read_all(db, self.root, NOW)
        sql = (
            db.execute("SELECT sql FROM sqlite_master WHERE name = 'event_rows'")
            .fetchone()[0]
            .replace("'typed', 'script', 'picked'", "'typed', 'picked'")
        )
        version = db.execute("PRAGMA schema_version").fetchone()[0]
        db.execute("PRAGMA writable_schema = ON")
        db.execute("UPDATE sqlite_master SET sql = ? WHERE name = 'event_rows'", (sql,))
        db.execute(f"PRAGMA schema_version = {version + 1}")
        db.execute("PRAGMA writable_schema = OFF")
        db.execute("PRAGMA user_version = 5")
        db.close()
        db = connection.connect(path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], schema.SCHEMA_VERSION)
        self.assertEqual(
            [r[0] for r in db.execute("SELECT text FROM events ORDER BY id")], ["keep me", "fine"]
        )
        db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES ('r','s','','','',0,'t','you','script','x',1)"
        )
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")


if __name__ == "__main__":
    unittest.main()


class ScriptMessages(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE events (ref, project, who, how, text, at, byte, cwd)")
        self.db.execute("CREATE TABLE read_scope (path TEXT)")
        self.db.execute("CREATE TABLE ignored (path TEXT, at TEXT)")
        self.db.execute("INSERT INTO read_scope VALUES ('*')")

    def add(self, ref, how, text):
        self.db.execute(
            "INSERT INTO events VALUES (?, 'p', 'you', ?, ?, ?, 0, '/work/alpha')",
            (ref, how, text, f"2026-11-06T00:00:{ref}Z"),
        )

    def test_a_project_run_only_by_scripts_still_shows_them_labelled(self):
        self.add("01", "script", "run the nightly job now")
        typed, sent = messages.card_messages(self.db, "p", 5)
        self.assertEqual((typed, unquoted(sent)), ([], ["run the nightly job now"]))

    def test_a_project_with_enough_typed_messages_hides_script_prompts(self):
        for ref in ("01", "02", "03"):
            self.add(ref, "typed", f"typed words number {ref}")
        self.add("04", "script", "run the nightly job")
        typed, sent = messages.card_messages(self.db, "p", 5)
        self.assertEqual((len(typed), sent), (3, []))


class Commits(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_DATE": "2026-11-06T10:00:00+0000",
            "GIT_COMMITTER_DATE": "2026-11-06T10:00:00+0000",
        }
        subprocess.run(["git", "init", "-q", "-b", "main", self.folder], check=True)
        for index in range(10):
            subprocess.run(
                [
                    "git",
                    "-C",
                    self.folder,
                    "commit",
                    "-q",
                    "--allow-empty",
                    "-m",
                    f"Change {index}\tnow",
                ],
                check=True,
                env=env,
            )

    def test_commits_come_from_git_with_their_sha_and_subject(self):
        rows = git.commit_rows(
            self.folder, "2026-11-06T00:00:00+00:00", "2026-11-07T00:00:00+00:00"
        )
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["subject"], "Change 9 now")
        self.assertRegex(rows[0]["sha"], "^[0-9a-f]{7,}$")

    def test_a_window_with_no_commits_shows_nothing(self):
        rows = git.commit_rows(self.folder, "2026-11-08T00:00:00+00:00")
        self.assertEqual(rows, [])

    def test_a_missing_folder_or_not_a_repo_gives_no_commits_and_no_error(self):
        self.assertEqual(git.commit_rows("/no/such/folder", "2026-11-06T00:00:00+00:00"), [])
        self.assertEqual(git.commit_rows("", "2026-11-06T00:00:00+00:00"), [])
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty)
        self.assertEqual(git.commit_rows(empty, "2026-11-06T00:00:00+00:00"), [])

    def commit(self, subject, when):
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_DATE": when,
            "GIT_COMMITTER_DATE": when,
        }
        subprocess.run(
            ["git", "-C", self.folder, "commit", "-q", "--allow-empty", "-m", subject],
            check=True,
            env=env,
        )

    def test_a_commit_at_midnight_belongs_to_the_new_day_only(self):
        self.commit("At midnight", "2026-11-07T00:00:00+0000")
        before = git.commit_rows(
            self.folder, "2026-11-06T00:00:00+00:00", "2026-11-07T00:00:00+00:00"
        )
        after = git.commit_rows(
            self.folder, "2026-11-07T00:00:00+00:00", "2026-11-08T00:00:00+00:00"
        )
        self.assertNotIn("At midnight", [row["subject"] for row in before])
        self.assertEqual([row["subject"] for row in after], ["At midnight"])

    def test_a_subject_cannot_forge_a_row_or_reach_the_terminal(self):
        self.commit("Good deadbeef  forged \x1b[31mred", "2026-11-06T11:00:00+0000")
        rows = git.commit_rows(
            self.folder, "2026-11-06T10:30:00+00:00", "2026-11-07T00:00:00+00:00"
        )
        self.assertEqual(len(rows), 1)
        self.assertNotIn("\x1b", rows[0]["subject"])
        self.assertNotIn(" ", rows[0]["subject"])


class Footers(unittest.TestCase):
    def test_plain_words_under_a_tick_are_the_reply_and_stay(self):
        text = "All good.\n\n✅ done\nnext deploy it"
        self.assertEqual(without_footer(text), text)

    def test_a_footer_with_a_real_key_line_still_goes(self):
        self.assertEqual(without_footer("All good.\n\n\U0001f9e0 tool\n said: yes"), "All good.")

"""The to-do list and `tabstop add`, one test per acceptance point of the 0.5.0 spec."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import sqlite3
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from tabstop.store import connection
from test_cli import RECENT
from test_output import Screen, plain

ID = r"t[0-9a-f]{8}"
AGENT_VARIABLES = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_CI", "CODEX_THREAD_ID")
OLD_STATUS_KEYS = {
    "version",
    "project",
    "folder",
    "store",
    "problems",
    "activity",
    "messages",
    "commits",
    "last_commit",
    "tests",
    "proof",
    "state",
    "rules",
    "decisions",
}


class TodoTest(Screen):
    def setUp(self):
        super().setUp()
        for name in AGENT_VARIABLES:
            self.env.pop(name, None)
        self.shop = self.repo("shop")
        self.other = self.repo("other")
        for name, folder in (("shop", self.shop), ("other", self.other)):
            FakeSession(self.root, f"s-{name}", cwd=str(folder), at=RECENT).ai(
                "Done.\ntabstop now: Started the work"
            )

    def todo(self, *arguments, cwd=None, **kwargs):
        return self.run_tabstop("todo", *arguments, cwd=cwd or self.shop, **kwargs)

    def add(self, text="Ask the bank about the invoice", *extra):
        done = self.todo("add", text, *extra)
        self.assertEqual(done.returncode, 0, done.stderr)
        return re.search(ID, done.stdout).group(0)

    def rows(self, sql="SELECT * FROM todos"):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        return db.execute(sql).fetchall()


class Basics(TodoTest):
    def test_todo_add_lists_with_who(self):
        added = self.todo("add", "Ask the bank about the GST invoice")
        self.assertEqual(added.returncode, 0, added.stderr)
        ident = re.search(ID, added.stdout).group(0)
        self.assertEqual(
            added.stdout.splitlines(),
            [
                f"Added {ident} to shop's to do list.",
                f"Close it with tabstop todo done {ident}.",
            ],
        )
        lines = self.todo().stdout.splitlines()
        self.assertEqual(lines[0], "shop to do")
        self.assertEqual(lines[1], "open      1")
        self.assertEqual(lines[3], "To do")
        self.assertEqual(lines[4], f"1. Ask the bank about the GST invoice.  today · you · {ident}")
        self.assertEqual(
            lines[-1],
            'Close one with tabstop todo done <id>. Add one with tabstop todo add "text".',
        )

    def test_todo_records_agent(self):
        self.env["CLAUDECODE"] = "1"
        self.add("Rename the backup folder")
        self.assertEqual([r["who"] for r in self.rows()], ["Claude"])
        self.env.pop("CLAUDECODE")
        self.env["CODEX_THREAD_ID"] = "019a-test"
        self.add("Record the demo again")
        self.assertEqual(sorted(r["who"] for r in self.rows()), ["Claude", "Codex"])
        self.env["CLAUDECODE"] = "1"  # Codex run from inside Claude Code is still Codex
        self.add("Third thing to do")
        self.assertEqual(self.rows("SELECT who FROM todos ORDER BY rowid")[-1]["who"], "Codex")

    def test_todo_done_reopen(self):
        ident = self.add()
        done = self.todo("done", ident)
        self.assertEqual(
            done.stdout.splitlines(),
            [
                f"Closed {ident}, Ask the bank about the invoice.",
                f"Undo with tabstop todo reopen {ident}.",
            ],
        )
        self.assertNotIn(ident, self.todo().stdout)
        shown = self.todo("--done").stdout
        self.assertIn(ident, shown)
        self.assertIn("Done", shown.splitlines())
        reopened = self.todo("reopen", ident)
        self.assertEqual(reopened.returncode, 0, reopened.stderr)
        self.assertIn(ident, self.todo().stdout)
        self.assertNotIn("Done", self.todo("--done").stdout.splitlines())

    def test_todo_edit_keeps_id(self):
        ident = self.add()
        edited = self.todo("edit", ident, "Ask the other bank")
        self.assertEqual(edited.returncode, 0, edited.stderr)
        self.assertIn(f"1. Ask the other bank.  today · you · {ident}", self.todo().stdout)
        self.assertEqual(len(self.rows()), 1)

    def test_todo_remove_asks(self):
        ident = self.add()
        kept = self.todo("remove", ident, stdin="n\n", tty=True)
        self.assertIn("Nothing was changed.", kept.stdout)
        self.assertEqual(len(self.rows()), 1)
        gone = self.todo("remove", ident, stdin="y\n", tty=True)
        self.assertEqual(gone.returncode, 0, gone.stderr)
        self.assertEqual(self.rows(), [])
        ident = self.add("Another one")
        self.assertEqual(self.todo("remove", ident, "--yes").returncode, 0)
        self.assertEqual(self.rows(), [])

    def test_unknown_id_is_refused(self):
        refused = self.todo("done", "t00000000")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("t00000000", refused.stderr)

    def test_todo_refuses_bad_text(self):
        key = "api_key=" + "A1b2C3d4E5f6G7h8I9j0"
        for text in ("x" * 201, f"Use {key} for the bank", "", "two\nlines"):
            refused = self.todo("add", text)
            self.assertEqual(refused.returncode, 2, text)
            self.assertNotIn(key, refused.stderr + refused.stdout)
        self.assertEqual(self.rows(), [])
        ident = self.add()
        self.assertEqual(self.todo("edit", ident, "x" * 201).returncode, 2)
        self.assertEqual(self.rows()[0]["text"], "Ask the bank about the invoice")

    def test_home_path_in_text_is_never_stored(self):
        home = "/home/" + "alice" + "/files"
        self.add(f"Move {home} somewhere")
        self.assertNotIn("alice", self.rows()[0]["text"])

    def test_todo_older_after_14_days(self):
        old = self.add("Try the volume snapshots")
        self.add("Fresh one")
        then = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
        db = connection.connect(self.db_path)
        db.execute("UPDATE todos SET added_at = ?, touched_at = ? WHERE id = ?", (then, then, old))
        db.commit()
        db.close()
        lines = self.todo().stdout.splitlines()
        self.assertEqual(lines[1], "open      1, and 1 older")
        self.assertEqual(lines.index("Older") - lines.index("To do"), 3)
        self.assertRegex(
            lines[lines.index("Older") + 1], rf"^1\. Try the volume snapshots\.  .* · you · {old}$"
        )
        json_ = json.loads(self.todo("--json").stdout)
        self.assertEqual(len(json_["todo"]), 1)
        self.assertEqual([i["id"] for i in json_["older"]], [old])

    def test_todo_project_flag(self):
        folder = self.dir
        added = self.todo("add", "Elsewhere", "--project", "other", cwd=folder)
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertIn("other's to do list", added.stdout)
        self.assertIn("Elsewhere.", self.todo("--project", "other", cwd=folder).stdout)
        self.assertNotIn("Elsewhere", self.todo().stdout)  # shop has none
        missing = self.todo("--project", "nowhere", cwd=folder)
        self.assertEqual(missing.returncode, 2)

    def test_todo_wrap_not_silent(self):
        refused = self.todo("--wrap")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("--wrap", refused.stderr)
        words = " ".join(f"word{n:02d}" for n in range(1, 25))
        self.todo("add", words)
        narrow = plain(self.run_tty("todo", "--project", "shop", columns=40)).splitlines()
        self.assertEqual(len(re.findall(r"word\d\d", "\n".join(narrow))), 24)
        self.assertTrue(all(len(line) <= 40 for line in narrow), narrow)

    def test_retired_open_not_in_todo(self):
        FakeSession(self.root, "s-open", cwd=str(self.shop), at=RECENT).ai(
            "Done.\ntabstop open: write the docs\ntabstop todo: ship it"
        )
        self.assertNotIn("write the docs", self.todo().stdout)
        self.assertNotIn("ship it", self.todo().stdout)
        self.assertEqual(json.loads(self.todo("--json").stdout)["todo"], [])

    def test_todo_json(self):
        ident = self.add()
        data = json.loads(self.todo("--json").stdout)
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["project"], "shop")
        item = data["todo"][0]
        self.assertEqual((item["id"], item["who"], item["done"]), (ident, "you", False))

    def test_ids_start_with_t_and_are_unique(self):
        ids = {self.add(f"Item number {n}") for n in range(5)}
        self.assertEqual(len(ids), 5)
        self.assertTrue(all(re.fullmatch(ID, i) for i in ids))


class Notes(TodoTest):
    def test_add_note_types(self):
        added = self.run_tabstop("add", "The export works", cwd=self.shop)
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertRegex(added.stdout, r"^Added now s[0-9a-f]{8} to shop\.\n$")
        self.assertEqual(
            self.run_tabstop("add", "rule", "Never touch the real store", cwd=self.shop).returncode,
            0,
        )
        self.assertEqual(
            self.run_tabstop("add", "decided", "We keep one store", "--project", "shop").returncode,
            0,
        )
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual([n["text"] for n in data["state"]][-1:], ["The export works"])
        self.assertEqual([n["text"] for n in data["rules"]], ["Never touch the real store"])
        self.assertEqual([n["text"] for n in data["decisions"]], ["We keep one store"])
        self.assertIn("The export works", self.run_tabstop("status", "shop").stdout)

    def test_add_records_who(self):
        self.env["CLAUDECODE"] = "1"
        self.assertEqual(self.run_tabstop("add", "Claude wrote this", cwd=self.shop).returncode, 0)
        sessions = {
            r[0]
            for r in self.rows("SELECT session FROM note_rows WHERE text = 'Claude wrote this'")
        }
        self.assertEqual(sessions, {"add-claude"})

    def test_add_refuses_what_a_note_refuses(self):
        words = " ".join(["word"] * 21)
        key = "password=" + "hunter2hunter2xx"
        for text in (words, f"Set {key}", "First. Second sentence here", "has: a colon"):
            refused = self.run_tabstop("add", text, cwd=self.shop)
            self.assertEqual(refused.returncode, 2, text)
            self.assertNotIn("hunter2", refused.stdout + refused.stderr)
        self.assertEqual(self.rows("SELECT * FROM note_rows WHERE session LIKE 'add-%'"), [])
        self.assertEqual(self.run_tabstop("add", "bogus", "x y", cwd=self.shop).returncode, 2)

    def test_added_notes_are_not_in_todo(self):
        self.run_tabstop("add", "A fact", cwd=self.shop)
        self.assertNotIn("A fact", self.todo().stdout)

    def test_a_rebuild_keeps_added_notes(self):
        from tabstop.store import reader

        self.run_tabstop("add", "A kept fact", cwd=self.shop)
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        reader.rebuild(db, self.root, force=True)
        text = db.execute("SELECT text FROM note_rows WHERE session LIKE 'add-%'").fetchall()
        self.assertEqual([r["text"] for r in text], ["A kept fact"])


class Status(TodoTest):
    def test_status_json_adds_todo_only(self):
        before = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual(set(before), OLD_STATUS_KEYS | {"todo", "todo_older"})
        self.assertEqual((before["todo"], before["todo_older"]), ([], 0))
        self.add("One thing")
        after = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual([i["text"] for i in after["todo"]], ["One thing"])
        for key in OLD_STATUS_KEYS:
            self.assertEqual(before[key], after[key], key)
        contract = json.loads(self.run_tabstop("status", "--json").stdout)
        self.assertEqual(contract["contract"], 2)

    def test_status_and_card_text_without_todo_are_unchanged(self):
        before = self.run_tabstop("status", "shop").stdout
        self.assertNotIn("To do", before)
        self.add()
        after = self.run_tabstop("status", "shop").stdout
        self.assertIn("To do", after.splitlines())
        lines = after.splitlines()
        at = lines.index("To do")
        end = lines.index("", at) if "" in lines[at:] else len(lines)
        stripped = "\n".join(lines[: at - 1] + lines[end:])
        self.assertEqual(plain(stripped).strip(), plain(before).strip())

    def test_status_section_is_capped_at_three(self):
        for n in range(5):
            self.add(f"Item number {n}")
        lines = self.run_tabstop("status", "shop").stdout.splitlines()
        at = lines.index("To do")
        self.assertEqual(sum(1 for line in lines[at:] if re.match(r"\d\. Item number", line)), 3)
        self.assertIn("2 more with tabstop todo", "\n".join(lines))

    def test_status_leaves_out_older_items_but_counts_them(self):
        old = self.add("Ancient")
        then = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
        db = connection.connect(self.db_path)
        db.execute("UPDATE todos SET added_at = ?, touched_at = ?", (then, then))
        db.commit()
        db.close()
        shown = self.run_tabstop("status", "shop").stdout
        self.assertNotIn("Ancient", shown)
        self.assertIn("1 older with tabstop todo", shown)
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual((data["todo"], data["todo_older"]), ([], 1))
        self.assertTrue(old)

    def test_overview_counts_open_items(self):
        self.add("a")
        self.add("b")
        self.assertRegex(self.run_tabstop("--all").stdout, r"(?m)^ *to do +2$")


class Store(TodoTest):
    def test_the_session_card_is_the_same_with_a_todo(self):
        from tabstop.render import card

        self.run_tabstop("status", "shop")
        now = datetime.now(timezone.utc)
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        project = db.execute("SELECT project FROM note_rows LIMIT 1").fetchone()["project"]
        before = card.card(db, project, now, card.CARD_CHARS)
        self.add("Something to do")
        self.assertEqual(card.card(db, project, now, card.CARD_CHARS), before)

    def test_old_store_upgrades_and_matches_a_fresh_one(self):
        fresh = connection.connect(self.db_path)
        self.addCleanup(fresh.close)
        want = [tuple(r) for r in fresh.execute("PRAGMA table_info(todos)")]
        self.assertTrue(want)
        fresh.execute("DROP TABLE todos")
        fresh.execute("PRAGMA user_version = 14")
        fresh.commit()
        fresh.close()
        upgraded = connection.connect(self.db_path)
        self.addCleanup(upgraded.close)
        self.assertEqual([tuple(r) for r in upgraded.execute("PRAGMA table_info(todos)")], want)
        self.assertEqual(upgraded.execute("PRAGMA user_version").fetchone()[0], 15)


class Review(TodoTest):
    """The findings of the 0.5.0 review, each with the reviewer's own scenario."""

    def folder(self, name, parent=None):
        folder = (parent or self.dir) / name
        folder.mkdir(parents=True, exist_ok=True)
        done = self.run_tabstop("install", "--here", tty=True, cwd=folder)
        self.assertEqual(done.returncode, 0, done.stderr)
        return folder

    def test_f1_notes_added_in_two_projects_stay_apart(self):
        first = self.run_tabstop("add", "Shop fact", cwd=self.shop)
        second = self.run_tabstop("add", "Other fact", cwd=self.other)
        shown = self.run_tabstop("show", first.stdout.split()[2], cwd=self.dir)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("Shop fact", shown.stdout)
        self.assertNotIn("Other fact", shown.stdout)
        self.assertEqual(second.returncode, 0, second.stderr)
        turns = [
            r["turn"] for r in self.rows("SELECT turn FROM event_rows WHERE session LIKE 'add-%'")
        ]
        self.assertEqual(len(set(turns)), 2)

    def test_f2_an_ignored_project_is_shut_out_of_todo_and_add(self):
        inst = self.folder("inst")
        self.run_tabstop("todo", "add", "Call the bank", "--project", "inst")
        self.assertEqual(self.run_tabstop("ignore", str(inst), tty=True).returncode, 0)
        for command in (
            ("todo", "--project", "inst"),
            ("todo", "add", "Second", "--project", "inst"),
            ("add", "A fact", "--project", "inst"),
        ):
            done = self.run_tabstop(*command, cwd=self.dir)
            self.assertEqual(done.returncode, 2, command)
            self.assertNotIn("Call the bank", done.stdout)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows("SELECT 1 FROM note_rows WHERE session LIKE 'add-%'"), [])

    def test_f3_a_rebuild_keeps_what_status_shows_for_an_added_note(self):
        from tabstop.store import reader

        self.folder("inst")
        self.assertEqual(
            self.run_tabstop("add", "Kept after rebuild", "--project", "inst").returncode, 0
        )
        self.assertIn("Kept after rebuild", self.run_tabstop("status", "inst").stdout)
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        reader.rebuild(db, self.root, force=True)
        shown = self.run_tabstop("status", "inst")
        self.assertIn("Kept after rebuild", shown.stdout)
        self.assertNotIn("nothing recorded", shown.stdout.lower() + shown.stderr.lower())

    def test_f4_a_project_with_only_tasks_is_in_status_and_overview(self):
        self.folder("inst")
        self.assertEqual(
            self.run_tabstop("todo", "add", "Call the bank", "--project", "inst").returncode, 0
        )
        status = self.run_tabstop("status", "inst")
        self.assertIn("To do", status.stdout.splitlines())
        self.assertIn("Call the bank", status.stdout)
        every = self.run_tabstop("--all")
        self.assertIn("inst", every.stdout)
        self.assertNotIn("nothing recorded", status.stdout.lower())

    def test_a_folder_shut_out_after_it_was_resolved_stores_nothing(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from unittest import mock

        from tabstop.cli.commands import todo as command
        from tabstop.core import projects
        from tabstop.store import scope

        folder = self.folder("inst")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        first = self.add_in(folder, "Kept")
        stale = command.Target(projects.project_id(str(folder)), "inst", str(folder))
        scope.ignore(db, str(folder))  # another process ignores it after this one resolved it
        runs = (
            lambda: command.add_item(db, stale, "Second", datetime.now(timezone.utc), False),
            lambda: command.add(db, SimpleNamespace(words=["A fact"], project="inst"), False),
            lambda: command.todo(
                db,
                SimpleNamespace(words=["done", first], project="inst", yes=False, done=False),
                False,
            ),
        )
        for run in runs:
            with (
                mock.patch.object(command, "target_of", return_value=stale),
                contextlib.redirect_stderr(io.StringIO()),
                contextlib.redirect_stdout(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                run()
        self.assertEqual(len(self.rows()), 1)
        self.assertIsNone(self.rows()[0]["done_at"])
        self.assertEqual(self.rows("SELECT 1 FROM note_rows WHERE session LIKE 'add-%'"), [])

    def add_in(self, folder, text):
        done = self.run_tabstop("todo", "add", text, "--project", folder.name, cwd=self.dir)
        self.assertEqual(done.returncode, 0, done.stderr)
        return re.search(ID, done.stdout).group(0)

    def test_a_project_with_only_old_items_is_still_in_status_and_overview(self):
        folder = self.folder("inst")
        old = self.add_in(folder, "Call the bank")
        then = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
        db = connection.connect(self.db_path)
        db.execute("UPDATE todos SET added_at = ?, touched_at = ? WHERE id = ?", (then, then, old))
        db.commit()
        db.close()
        status = self.run_tabstop("status", "inst")
        self.assertNotIn("nothing recorded", status.stdout.lower())
        self.assertIn("1 older", status.stdout)
        self.assertIn("inst", self.run_tabstop("--all").stdout)

    def test_an_item_edited_while_the_remove_prompt_is_open_is_not_removed(self):
        import contextlib
        import io
        from datetime import datetime as moment
        from unittest import mock

        from tabstop.cli.commands import todo as command
        from tabstop.core import projects
        from tabstop.store import todos

        folder = self.folder("inst")
        ident = self.add_in(folder, "Call the bank")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        where = command.Target(projects.project_id(str(folder)), "inst", str(folder))
        item = todos.get(db, where.project, ident)

        def answered(*_args, **_kwargs):
            other = connection.connect(self.db_path)  # another process edits it meanwhile
            other.execute("UPDATE todos SET text = ? WHERE id = ?", ("Call the other bank", ident))
            other.commit()
            other.close()
            return True

        with (
            mock.patch.object(command, "confirmed", answered),
            contextlib.redirect_stderr(io.StringIO()),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            command.change_item(
                db, where, "remove", item, [], moment.now(timezone.utc), False, False
            )
        self.assertEqual([row["text"] for row in self.rows()], ["Call the other bank"])

    def test_a_to_do_only_test_folder_waits_behind_all_like_any_project(self):
        self.folder("inst")  # self.dir is a temporary folder, so every project here is a test one
        self.run_tabstop("todo", "add", "Call the bank", "--project", "inst")
        self.assertNotIn("no session notes yet", self.run_tabstop(cwd=self.dir).stdout)
        self.assertIn("no session notes yet", self.run_tabstop("--all", cwd=self.dir).stdout)
        data = json.loads(self.run_tabstop("--json", cwd=self.dir).stdout)
        self.assertNotIn("inst", [row["project"] for row in data["projects"]])
        self.assertGreaterEqual(data["older_not_shown"], 1)

    def test_an_item_removed_by_another_process_is_reported_not_a_traceback(self):
        import contextlib
        import io
        from datetime import datetime as moment
        from unittest import mock

        from tabstop.cli.commands import todo as command
        from tabstop.core import projects
        from tabstop.store import todos

        folder = self.folder("inst")
        ident = self.add_in(folder, "Call the bank")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        where = command.Target(projects.project_id(str(folder)), "inst", str(folder))
        item = todos.get(db, where.project, ident)
        other = connection.connect(self.db_path)
        other.execute("DELETE FROM todos WHERE id = ?", (ident,))
        other.commit()
        other.close()
        for action in ("done", "remove"):
            with (
                mock.patch.object(command, "confirmed", lambda *_a, **_k: True),
                contextlib.redirect_stderr(io.StringIO()),
                contextlib.redirect_stdout(io.StringIO()),
                self.assertRaises(SystemExit) as stop,
            ):
                command.change_item(
                    db, where, action, item, [], moment.now(timezone.utc), False, False
                )
            self.assertEqual(stop.exception.code, 2, action)

    def test_to_do_only_folders_with_one_name_are_told_apart(self):
        self.folder("app", self.dir / "client-a")
        self.folder("app", self.dir / "client-b")
        for parent in ("client-a", "client-b"):
            done = self.run_tabstop(
                "todo", "add", "Call", "--project", str(self.dir / parent / "app"), cwd=self.dir
            )
            self.assertEqual(done.returncode, 0, done.stderr)
        shown = self.run_tabstop("--all", cwd=self.dir).stdout
        self.assertIn("client-a/app", shown)
        self.assertIn("client-b/app", shown)

    def test_the_newest_of_two_notes_at_one_moment_is_the_later_one(self):
        from types import SimpleNamespace

        from tabstop.cli.commands.search import earlier_states

        def note(ref):
            return SimpleNamespace(
                type="state", status="standing", project="p", at="2026-12-01T10:00:00", ref=ref
            )

        first, second = note("z9"), note("a1")
        self.assertEqual(earlier_states([first, second]), frozenset({"z9"}))

    def test_a_read_after_the_folder_was_shut_out_shows_nothing(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from unittest import mock

        from tabstop.cli.commands import todo as command
        from tabstop.core import projects
        from tabstop.store import scope

        folder = self.folder("inst")
        ident = self.add_in(folder, "Call the bank")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        stale = command.Target(projects.project_id(str(folder)), "inst", str(folder))
        scope.ignore(db, str(folder))
        asked = []
        for words in ([], ["remove", ident]):
            out = io.StringIO()
            options = SimpleNamespace(words=words, project="inst", yes=False, done=False)
            with (
                mock.patch.object(command, "target_of", return_value=stale),
                mock.patch.object(command, "confirmed", lambda *a, **_k: asked.append(a) or True),
                contextlib.redirect_stderr(io.StringIO()),
                contextlib.redirect_stdout(out),
                self.assertRaises(SystemExit),
            ):
                command.todo(db, options, False)
            self.assertNotIn("Call the bank", out.getvalue())
        self.assertEqual(asked, [])
        self.assertEqual(len(self.rows()), 1)

    def test_a_read_runs_in_the_same_transaction_as_its_authorization_check(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from unittest import mock

        from tabstop.cli.commands import todo as command
        from tabstop.core import projects

        folder = self.folder("inst")
        ident = self.add_in(folder, "Call the bank")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        target = command.Target(projects.project_id(str(folder)), "inst", str(folder))
        seen = []
        for name in ("listing", "get"):
            real = getattr(command.todos, name)

            def spy(*args, _real=real, **kwargs):
                seen.append(args[0].in_transaction)
                return _real(*args, **kwargs)

            words = [] if name == "listing" else ["done", ident]
            options = SimpleNamespace(words=words, project="inst", yes=False, done=False)
            with (
                mock.patch.object(command, "target_of", return_value=target),
                mock.patch.object(command.todos, name, spy),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                command.todo(db, options, False)
        self.assertTrue(seen and all(seen), seen)
        self.assertFalse(db.in_transaction)

    def age(self, ident):
        then = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
        db = connection.connect(self.db_path)
        db.execute(
            "UPDATE todos SET added_at = ?, touched_at = ? WHERE id = ?", (then, then, ident)
        )
        db.commit()
        db.close()

    def test_the_overview_json_lists_a_project_with_only_to_do_items(self):
        self.folder("inst")
        self.run_tabstop("todo", "add", "Call the bank", "--project", "inst")
        data = json.loads(self.run_tabstop("--json", "--all").stdout)
        names = [row["project"] for row in data["projects"]]
        self.assertIn("inst", names)
        self.assertEqual(
            set(data["projects"][names.index("inst")]),
            set(data["projects"][names.index("shop")]),
        )

    def test_the_overview_counts_an_old_item_of_a_project_with_notes(self):
        old = self.add("Try the volume snapshots")
        self.age(old)
        shown = self.run_tabstop("--all", cwd=self.dir).stdout
        self.assertIn("0, and 1 older", shown)

    def test_two_recorded_projects_with_one_name_ask_for_the_project_flag(self):
        for parent in ("a", "b"):
            folder = self.dir / parent / "demo"
            folder.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(folder)], check=True)
            FakeSession(self.root, f"s-{parent}", cwd=str(folder), at=RECENT).ai(
                "Done.\ntabstop now: Started"
            )
        for command in (("todo",), ("todo", "add", "Check"), ("add", "A fact")):
            done = self.run_tabstop(*command, "--project", "demo", cwd=self.dir)
            self.assertEqual(done.returncode, 2, command)
            self.assertIn(
                f"tabstop {command[0]} --project ", " ".join(done.stderr.split()), command
            )

    def test_a_section_flag_is_not_answered_with_the_to_do_screen(self):
        self.folder("inst")
        self.run_tabstop("todo", "add", "Call the bank", "--project", "inst")
        shown = self.run_tabstop("status", "inst", "--progress")
        self.assertNotIn("Call the bank", shown.stdout)
        self.assertIn("Call the bank", self.run_tabstop("status", "inst").stdout)

    def test_f5_a_name_two_installed_folders_share_is_refused(self):
        first = self.folder("twin", self.dir / "a")
        second = self.folder("twin", self.dir / "b")
        for command in (("todo", "add", "Check invoice"), ("add", "A fact")):
            done = self.run_tabstop(*command, "--project", "twin", cwd=self.dir)
            self.assertEqual(done.returncode, 2, command)
            self.assertIn("2 folders are named twin", done.stderr)
            self.assertIn(f"tabstop {command[0]} --project ", " ".join(done.stderr.split()) + " ")
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.rows("SELECT 1 FROM note_rows WHERE session LIKE 'add-%'"), [])
        done = self.run_tabstop(
            "todo", "add", "Check invoice", "--project", str(second), cwd=self.dir
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(first.is_dir())

    def test_f6_a_marker_in_the_text_does_not_hide_a_secret(self):
        text = "Keep [redacted] and password=" + "hunter2hunter2xx"
        for command in (("todo", "add"), ("add",)):
            done = self.run_tabstop(*command, text, cwd=self.shop)
            self.assertEqual(done.returncode, 2, command)
            self.assertNotIn("hunter2", done.stdout + done.stderr)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.rows("SELECT 1 FROM note_rows WHERE session LIKE 'add-%'"), [])
        self.assertEqual(self.todo("add", "Keep [redacted] as a word").returncode, 0)

    def test_f7_remove_json_is_one_document_for_yes_and_no(self):
        for answer, removed in (("n\n", False), ("y\n", True)):
            ident = self.add(f"Item {answer.strip()}")
            done = self.todo("remove", ident, "--json", stdin=answer, tty=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            data = json.loads(done.stdout)
            self.assertEqual(data["item"]["id"], ident)
            self.assertEqual(data["removed"], removed)
            self.assertEqual(bool([r for r in self.rows() if r["id"] == ident]), not removed)

    def test_f8_contract_output_is_the_same_with_tasks(self):
        stamp = re.compile(r'"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"')
        calls = (
            ("status", "--json"),
            ("status", "shop", "--json"),
            ("search", "Started", "--json"),
        )

        def contract():
            return [stamp.sub("0", self.run_tabstop(*call).stdout) for call in calls]

        self.run_tabstop()
        before = contract()
        self.assertTrue(all(json.loads(doc)["contract"] == 2 for doc in before))
        self.add("One task")
        self.add("Two task", "--project", "other")
        self.assertEqual(contract(), before)

    def test_f1_concurrent_adds_never_share_a_turn(self):
        import subprocess

        command = [sys.executable, str(Path(__file__).resolve().parent.parent / "tabstop.py")]
        self.run_tabstop("status", "shop")  # the store exists before the race starts
        runs = [
            subprocess.Popen(
                [*command, "add", f"Fact number {n}", "--project", "shop"],
                env=self.env,
                cwd=self.dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for n in range(8)
        ]
        for run in runs:
            _, errors = run.communicate(timeout=60)
            self.assertEqual(run.returncode, 0, " ".join(errors.split()))  # one line for tagrun
        turns = [
            r["turn"] for r in self.rows("SELECT turn FROM event_rows WHERE session LIKE 'add-%'")
        ]
        self.assertEqual(len(turns), 8)
        self.assertEqual(len(set(turns)), 8, turns)

    def test_a_log_file_removed_while_the_store_is_opened_is_not_an_error(self):
        import os
        from unittest import mock

        self.run_tabstop("status", "shop")
        real = os.chmod
        for suffix in ("-wal", "-shm"):
            with self.subTest(suffix):
                side = Path(f"{self.db_path}{suffix}")
                side.touch()
                removed = []

                def vanishing(target, mode, _side=side, _removed=removed):
                    if str(target) == str(_side):
                        _side.unlink()  # the last other connection closed just now
                        _removed.append(target)
                    real(target, mode)

                with mock.patch.object(os, "chmod", vanishing):
                    connection.connect(self.db_path).close()
                self.assertTrue(removed)

    def test_an_ignored_folder_is_refused_without_project_too(self):
        inst = self.folder("inst")
        self.run_tabstop("todo", "add", "Call the bank", "--project", "inst")
        self.assertEqual(self.run_tabstop("ignore", str(inst), tty=True).returncode, 0)
        for command in (("todo",), ("todo", "add", "Second"), ("add", "A fact")):
            done = self.run_tabstop(*command, cwd=inst)
            self.assertEqual(done.returncode, 2, (command, done.stdout, done.stderr))
            self.assertNotIn("Call the bank", done.stdout)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows("SELECT 1 FROM note_rows WHERE session LIKE 'add-%'"), [])

    def test_an_ignored_folder_with_sessions_is_refused_without_project(self):
        FakeSession(self.root, "s-ign", cwd=str(self.other), at=RECENT).ai("Done.\ntabstop now: x")
        self.assertEqual(self.run_tabstop("ignore", str(self.other), tty=True).returncode, 0)
        for command in (("todo",), ("todo", "add", "Second"), ("add", "A fact")):
            done = self.run_tabstop(*command, cwd=self.other)
            self.assertEqual(done.returncode, 2, (command, done.stdout, done.stderr))
        self.assertEqual(self.rows(), [])

    def test_an_upgraded_store_answers_contract_reads_before_a_plain_command(self):
        self.run_tabstop()
        db = connection.connect(self.db_path)
        db.execute("DROP TABLE todos")
        db.execute("PRAGMA user_version = 14")
        db.commit()
        db.close()
        done = self.run_tabstop("status", "--json")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(json.loads(done.stdout)["contract"], 2)
        raw = sqlite3.connect(self.db_path)  # connect() would upgrade it, so look without it
        self.addCleanup(raw.close)
        self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 14)  # read-only still


if __name__ == "__main__":
    unittest.main()

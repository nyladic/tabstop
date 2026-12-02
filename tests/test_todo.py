"""The to-do list and `tabstop add`, one test per acceptance point of the 0.5.0 spec."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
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


if __name__ == "__main__":
    unittest.main()

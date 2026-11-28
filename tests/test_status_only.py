"""0.3.0 is status only: no to-do list, no model commands, and old to-do lines still read."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tabstop.cli import help as helptext
from tabstop.hooks import session
from test_cli import ROOT, CliTest

REMOVED = ("todo", "done", "reopen", "review", "watch", "report", "standup", "ask", "init")
KEPT = (
    "status check agents resume search show whats-new install uninstall folders ignore forget "
    "unforget erase"
).split()
OLD_LINES = (
    "tabstop todo: Wire the zebra exporter.",
    "tabstop ask: Pick the quokka currency.",
    "tabstop idea: Try a narwhal theme.",
)
TODO_WORDS = re.compile(r"to do|to-do|todo|needs? you|\bidea|zebra|quokka|narwhal", re.I)


class Commands(CliTest):
    def test_removed_names_are_unknown(self):
        for name in (*REMOVED, "later", "pending"):
            with self.subTest(name):
                result = self.run_tabstop(name)
                self.assertEqual(result.returncode, 2, name)
                self.assertIn(f"Tabstop has no command '{name}'", result.stderr)
                self.assertEqual(result.stdout, "")
                helped = self.run_tabstop("help", name)
                self.assertEqual(helped.returncode, 2, name)
                self.assertIn(f"Tabstop has no command '{name}'", helped.stderr)

    def test_help_lists_the_fifteen(self):
        out = self.run_tabstop("--help").stdout
        self.assertIn("Press Tab, see where you stopped.", out)
        self.assertEqual(sorted(helptext.COMMANDS), sorted(KEPT))
        for name in KEPT:
            self.assertRegex(out, rf"(?m)^{re.escape(name)}\s")
        for name in REMOVED:
            self.assertNotRegex(out, rf"(?m)^{name}\s")
        self.assertNotRegex(
            out, r"(?i)to do item|to do list|to-do|\btodo\b|\bidea|your Claude\b(?! Code)"
        )
        for name in KEPT:
            sub = self.run_tabstop(name, "--help")
            self.assertEqual(sub.returncode, 0, name)
            self.assertNotRegex(
                sub.stdout, r"(?i)to do item|to do list|to-do|\btodo\b|\bidea", name
            )

    def test_no_module_calls_the_model(self):
        gone = ["ask", "cli/commands/report.py", "cli/commands/init.py", "cli/commands/review.py"]
        gone += ["core/report.py", "core/standup.py", "core/review.py", "core/watch.py"]
        gone += ["render/pending.py"]
        for name in gone:
            self.assertFalse((ROOT / "src" / "tabstop" / name).exists(), name)
        for path in (ROOT / "src" / "tabstop").rglob("*.py"):
            body = path.read_text()
            self.assertNotRegex(
                body, r"--no-model|run_claude|\"claude\", \"-p\"|which\(.claude.", str(path)
            )

    def test_status_flags_for_todos_are_gone(self):
        self.session().ai("tabstop now: here")
        for flag in ("--todo", "--done", "--pending", "--open"):
            result = self.run_tabstop("status", "alpha", flag)
            self.assertEqual(result.returncode, 2, flag)


class Docs(unittest.TestCase):
    """No shipped text sends a reader to a command or a screen that no longer exists."""

    REMOVED = re.compile(
        r"`?tabstop (todo|done|reopen|review|watch|report|standup|ask|init)\b"
        r"|`(todo|review|standup|report)`"
        r"|\bstatus and `review`|\breview --conflicts|\bto do items?\b|\bto-do\b"
    )

    def test_docs_name_no_removed_command(self):
        found = []
        root = Path(__file__).resolve().parent.parent
        for path in [root / "README.md", root / "CHANGELOG.md", *(root / "docs").glob("*.md")]:
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if self.REMOVED.search(line):
                    found.append(f"{path.name}:{number}")
        # the changelog and the contract page say once that the to-do list is gone
        self.assertEqual([f for f in found if not f.startswith(("CHANGELOG", "json-contract"))], [])

    def test_docs_give_the_contract_number_the_code_prints(self):
        root = Path(__file__).resolve().parent.parent
        for path in [root / "README.md", *(root / "docs").glob("*.md")]:
            self.assertNotIn('"contract": 1', path.read_text(), path.name)
            self.assertNotIn("contract 1", path.read_text(), path.name)

    def test_the_source_names_no_removed_command_in_its_text(self):
        found = []
        for path in (Path(__file__).resolve().parent.parent / "src").rglob("*.py"):
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if self.REMOVED.search(line):
                    found.append(f"{path.name}:{number}")
        self.assertEqual(found, [])


class Notes(CliTest):
    def test_card_asks_only_for_now_decided_rule(self):
        text = session.NOTE_INSTRUCTION
        for tag in ("now", "decided", "rule"):
            self.assertIn(f"`tabstop {tag}:", text)
        self.assertNotRegex(text, r"todo|\bask\b|idea|dropped|done:|tabstop done|bare action")
        self.assertNotIn("tabstop open", text)

    def test_next_prompt_help_names_only_three_tags(self):
        fake = self.session()
        fake.ai("tabstop wibble: broken")
        fake.typed("go on")
        result = self.run_tabstop(
            "prompt",
            stdin=json.dumps({"cwd": "/work/alpha", "session_id": "s1", "prompt": "next"}),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(result.stdout, r"todo|\bask,|idea|dropped")

    def old_session(self):
        fake = self.session()
        fake.ai("tabstop now: Exporter work is under way.\n" + "\n".join(OLD_LINES))
        fake.typed("carry on")
        fake.ai("tabstop decided: Keep sqlite, because it is simple.")
        return fake

    def test_old_lines_still_parse_and_store(self):
        fake = self.old_session()
        self.run_tabstop()
        ref = self.note_id("Wire the zebra exporter.")
        fake.ai(
            f"tabstop done: {ref}, shipped.\n"
            f"tabstop dropped: {self.note_id('Try a narwhal theme.')}"
        )
        self.assertEqual(self.run_tabstop("status", "alpha").returncode, 0)
        db = sqlite3.connect(self.db_path)
        kinds = {row[0] for row in db.execute("SELECT DISTINCT type FROM notes")}
        self.assertTrue({"open", "done", "decided", "state"} <= kinds, kinds)
        stored = {row[0]: row[1] for row in db.execute("SELECT ref, text FROM notes")}
        for text in ("Pick the quokka currency.", "Try a narwhal theme."):
            self.assertIn(text, stored.values())
        self.assertEqual(
            sum(ref[0] in "qiwx" for ref in stored), 4, stored
        )  # ask, idea, dropped, done
        text = {row[0] for row in db.execute("SELECT text FROM notes")}
        self.assertIn("Wire the zebra exporter.", text)

    def test_old_todos_show_nowhere(self):
        fake = self.old_session()
        self.run_tabstop()
        ref = self.note_id("Wire the zebra exporter.")
        fake.ai(f"tabstop done: {ref}, shipped.")
        shown = {
            "overview": self.run_tabstop(),
            "overview all": self.run_tabstop("--all"),
            "overview json": self.run_tabstop("--json"),
            "status": self.run_tabstop("status", "alpha"),
            "status all": self.run_tabstop("status", "alpha", "--all"),
            "status rich": self.run_tabstop("status", "alpha", "--json", "--rich"),
            "check": self.run_tabstop("check", "alpha"),
            "agents": self.run_tabstop("agents", "--since", "2020-01-01"),
            "hook": self.run_tabstop("hook", stdin=json.dumps({"cwd": "/work/alpha"})),
        }
        for name, result in shown.items():
            with self.subTest(name):
                self.assertIn(result.returncode, (0, 1), result.stderr)
                self.assertNotRegex(result.stdout, TODO_WORDS)
        self.assertNotRegex(shown["status"].stdout + shown["overview"].stdout, r"review")
        card = json.loads(shown["hook"].stdout)["hookSpecificOutput"]["additionalContext"]
        body = card.split("Tabstop keeps this project's notes")[0]
        self.assertNotRegex(body, TODO_WORDS)
        self.assertIn("Keep sqlite", body)

    def test_old_todos_are_not_in_the_json_feed_or_search(self):
        fake = self.old_session()
        self.run_tabstop()
        ref = self.note_id("Wire the zebra exporter.")
        fake.ai(f"tabstop done: {ref}, shipped.")
        self.run_tabstop()
        feed = self.run_tabstop("whats-new", "--json")
        self.assertEqual(feed.returncode, 0, feed.stderr)
        doc = json.loads(feed.stdout)
        self.assertEqual(doc["contract"], 2)
        self.assertNotIn("done", {event["type"] for event in doc["events"]})
        self.assertNotRegex(feed.stdout, r"zebra|quokka|narwhal")
        found = json.loads(self.run_tabstop("search", "--json", "--", "zebra").stdout)
        self.assertEqual(found["contract"], 2)
        self.assertEqual(found["notes"], [])
        status = json.loads(self.run_tabstop("status", "--json").stdout)
        self.assertEqual(status["contract"], 2)
        for entry in status["projects"]:
            self.assertNotIn("pending", entry)
        self.assertIn("decided", status["projects"][0])

    def test_show_of_an_old_todo_is_not_a_current_note(self):
        self.old_session()
        self.run_tabstop()
        ref = self.note_id("Wire the zebra exporter.")
        shown = self.run_tabstop("show", "--json", "--", ref)
        self.assertNotEqual(shown.returncode, 0)
        plain = self.run_tabstop("show", ref)
        self.assertEqual(plain.returncode, 2, plain.stderr)
        self.assertNotIn("Traceback", plain.stderr)
        self.assertIn("No message has the ID", plain.stderr)
        self.assertEqual(plain.stdout, "")

    def test_a_shared_retired_id_is_no_problem(self):
        one, two = self.session("s1"), self.session("s2")
        one.ai("tabstop now: here\ntabstop todo: Wire the zebra exporter.", uuid="same-1")
        two.ai("tabstop now: here\ntabstop todo: Pick the quokka currency.", uuid="same-1")
        for args in (("status", "alpha", "--all"), ("status", "--json")):
            shown = self.run_tabstop(*args).stdout
            self.assertNotRegex(shown, r"zebra|quokka|shares its ID|belongs to two")

    def test_a_prefix_of_two_retired_ids_is_unknown_not_ambiguous(self):
        self.old_session()
        self.run_tabstop()
        db = sqlite3.connect(self.db_path)
        for number, text in enumerate(("Wire the zebra exporter.", "Pick the quokka currency.")):
            db.execute("UPDATE note_rows SET ref = ? WHERE text = ?", (f"o123456a{number}", text))
        db.commit()
        db.close()
        shown = self.run_tabstop("show", "o12345")
        self.assertEqual(shown.returncode, 2)
        self.assertNotIn("starts", shown.stderr)
        self.assertNotIn("o123456a0", shown.stderr)
        doc = json.loads(self.run_tabstop("show", "--json", "--", "o12345").stdout)
        self.assertEqual(doc["error"]["code"], "unknown_id")

    def test_a_note_aimed_at_a_retired_one_raises_no_problem_and_no_effect(self):
        fake = self.old_session()
        self.run_tabstop()
        ref = self.note_id("Wire the zebra exporter.")
        fake.ai(
            f"tabstop rule: Never skip the tests, was: {ref}\ntabstop decided: Ship it, was: {ref}"
        )
        for args in (("status", "alpha", "--all"), ("status", "alpha", "--json", "--rich")):
            shown = self.run_tabstop(*args).stdout
            self.assertNotIn(ref, shown, args)
            self.assertNotRegex(shown, r"older note|wrong-type|tried to", args)
        decided = self.note_id("Ship it")
        doc = json.loads(self.run_tabstop("show", "--json", "--", decided).stdout)
        self.assertFalse(doc["truncated"])
        self.assertEqual(doc["note"]["history"], [])

    def test_a_note_in_another_project_aimed_at_a_retired_one_raises_no_problem(self):
        self.old_session()
        self.run_tabstop()
        ref = self.note_id("Wire the zebra exporter.")
        self.session("s2", cwd="/work/beta").ai(f"tabstop decided: Ship it, was: {ref}")
        for args in (("status", "beta", "--all"), ("status", "beta", "--json", "--rich")):
            shown = self.run_tabstop(*args).stdout
            self.assertNotIn(ref, shown, args)
            self.assertNotRegex(shown, r"another project|tried to", args)

    def test_an_unknown_target_still_marks_the_history_truncated(self):
        fake = self.old_session()
        fake.ai("tabstop decided: Keep it small, was: d00000000")
        self.run_tabstop()
        doc = json.loads(
            self.run_tabstop("show", "--json", "--", self.note_id("Keep it small")).stdout
        )
        self.assertTrue(doc["truncated"])

    def test_a_unique_prefix_of_a_retired_id_still_reaches_forget(self):
        self.old_session()
        self.run_tabstop()
        ref = self.note_id("Wire the zebra exporter.")
        result = self.run_tabstop("forget", ref[:7], "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_the_fix_commands_still_work_on_an_old_todo(self):
        fake = self.old_session()
        self.run_tabstop()
        ref = self.note_id("Wire the zebra exporter.")
        done = self.note_id("Try a narwhal theme.")
        fake.ai(f"tabstop done: {ref}, shipped.")
        for command in ("forget", "unforget"):
            result = self.run_tabstop(command, ref, "--yes")
            self.assertEqual(result.returncode, 0, (command, result.stderr))
            self.assertNotIn("Traceback", result.stderr)
        erased = self.run_tabstop("erase", done, "--yes")
        self.assertEqual(erased.returncode, 0, erased.stderr)
        self.assertNotIn("Traceback", erased.stderr)
        self.assertEqual(self.run_tabstop("status", "alpha").returncode, 0)

    def test_no_note_problem_about_closing(self):
        fake = self.old_session()
        self.run_tabstop()
        decided = self.note_id("Keep sqlite, because it is simple.")
        fake.ai(f"tabstop done: {decided}, nope.\ntabstop done: x00000000, none.")
        for args in (("status", "alpha", "--all"), ("status", "alpha", "--json", "--rich")):
            out = self.run_tabstop(*args).stdout
            self.assertNotRegex(out, r"close|wrong-type|unknown-target|Only to do")


if __name__ == "__main__":
    unittest.main()

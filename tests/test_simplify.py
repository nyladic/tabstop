"""No chat, ask picks note IDs only from notes, no quiet, one record format, and the new note
instruction."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import importlib.util
import json
import os
import pty
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tabstop.core.projects as tabstop_projects
from fake import START, FakeSession
from fake import seed as fake_seed
from tabstop.core import view as tabstop_view
from tabstop.core import viewtypes
from tabstop.core.notes import note_ref, parse_line, parse_reply
from tabstop.hooks import session
from tabstop.render import card as render_card
from tabstop.render import status
from tabstop.render import text as render_text
from tabstop.render.grid import MAX_WIDTH, Grid
from tabstop.store import actions, connection, reader
from v2kit import blocks, header, line

NOW = START + timedelta(hours=2)
ALPHA = tabstop_projects.project_id("/work/alpha")
INSTRUCTION = """\
Tabstop keeps this project's notes between sessions. When something new happens, end the reply with note lines, as the very last lines. One fact per note, in one type.
`tabstop now:` where the work stands now, only when it changed. Never a choice or its reason.
`tabstop decided:` a choice, plan or date the user made or agreed to, even casually, because why.
`tabstop rule:` what must always or never be done from now on.
`tabstop todo:` a task left for later.
`tabstop ask:` something only the user can decide or do.
`tabstop idea:` something the user is only considering. Anything left for later is a todo, ask or idea, never decided.
`tabstop done: <id>` closes one that is finished.
`tabstop dropped: <id>` closes one stopped without finishing, such as an idea not pursued.
If a note Tabstop has shown you already says it, write nothing. When a note changes one, add its id, as in `tabstop decided: what, because why, was: <id>`. Use only an ID Tabstop has shown you.
After the type, write one short plain sentence of about 12 words at most, with no colons or semicolons. Two facts are two notes. Keep the name, number or file that matters.
Name the thing directly. Never start a note with "You". Write a todo as a bare action, with no subject, and name Claude for what Claude does, e.g.
`tabstop todo: Add a PDF export for invoices.`
`tabstop decided: Invoices stay in SQLite, because it needs no server.`
`tabstop rule: Claude runs the tests before every commit.`
Record only what the user said or what you did. Say the user chose something only if their own words did. Never write a next step or your own plan. Nothing new, no line. Never write a secret, password, token or key.
To look something up, run `tabstop search <words>`."""  # noqa: E501


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-simplify-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.db = connection.connect(self.dir / "store.db")
        self.addCleanup(self.db.close)

    def read(self, now=NOW):
        reader.read_all(self.db, self.root, now)
        return tabstop_view.view(self.db, now)

    def record(self, now=NOW):
        return tabstop_ask.build_record(self.db, self.read(now), ALPHA, now)

    def ask(self, ids, now=NOW, **kwargs):
        seen = self.read(now)
        calls = []

        def fake(message, schema=""):
            calls.append((message, schema))
            return {"ids": ids}

        with mock.patch.object(tabstop_ask, "ask_claude", fake):
            text = tabstop_ask.ask(
                self.db, seen, ALPHA, seen.names[ALPHA], "what do we use?", now=now, **kwargs
            )
        return text, calls


class NoChat(unittest.TestCase):
    def test_no_chat_module_remains(self):
        self.assertIsNone(importlib.util.find_spec("tabstop.chat"))
        self.assertFalse((ROOT / "src" / "tabstop" / "chat.py").exists())

    def test_chat_is_an_unknown_command(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), "chat"],
            text=True,
            capture_output=True,
            timeout=60,
            env={**os.environ, "TABSTOP_DB": os.devnull + ".missing"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Tabstop has no command 'chat'", result.stderr)


class Record(Store):
    pass









class Validation(Store):
    def setUp(self):
        super().setUp()
        a = FakeSession(self.root, "a", cwd="/work/alpha")
        self.one = note_ref(
            "decided", a.ai("tabstop decided: use sqlite, because it is built in"), 0
        )
        self.two = note_ref("rule", a.ai("tabstop rule: no new dependencies"), 0)





class Output(Store):
    pass









class Rows(unittest.TestCase):
    """Answer rows as ask draws them: at the tab stop, the text in its column, the ID and day on the
    right. The safety
    properties the older record rows had are kept here for the row path every screen now shares."""

    def note(self, text, note_type="decided", at="2026-11-01T10:00:00Z", ref="d1a2b3c4d"):
        return viewtypes.Status(
            ref=ref,
            project=ALPHA,
            session="s",
            type=note_type,
            text=text,
            target="",
            at=at,
            status="standing",
        )

    def rows(self, notes, width=None):
        today = NOW.astimezone().date()
        grid = Grid(width or MAX_WIDTH)
        return [
            row
            for n in notes
            for row in grid.row(
                "decided",
                render_text.printable(render_text.shown(n.text)),
                n.ref,
                render_text.short_day(n.at, today),
            )
        ]

    def test_the_columns(self):
        rows = self.rows(
            [self.note("a"), self.note("b", "open", "2025-06-01T10:00:00Z", ref="o1a2b3c4d")]
        )
        self.assertEqual(rows[0], line(None, "decided", "a", "d1a2b3c4d", "1 Nov", named=False))
        self.assertRegex(rows[1], r"^decided     b +o1a2b3c4d +1 Jun 2025$")
        self.assertEqual(
            [render_text.cells(row) for row in rows], [96, 96]
        )  # the date ends at the width

    def test_long_text_wraps_whole_and_the_id_and_date_stay_on_the_first_line(self):
        long = " ".join(f"word{number}" for number in range(40))
        for width in (80, 96):
            rows = self.rows([self.note(long)], width)
            self.assertGreater(len(rows), 1, width)
            self.assertEqual(render_text.cells(rows[0]), width)
            self.assertNotIn("…", "\n".join(rows))
            self.assertTrue(rows[0].startswith("decided     word0 word1"))
            self.assertTrue(rows[0].endswith("d1a2b3c4d      1 Nov"), rows[0])
            self.assertEqual(" ".join(" ".join(rows).split()).count("word39"), 1)

    def test_newlines_become_spaces_and_a_long_line_wraps_whole(self):
        rows = self.rows([self.note("line one\nline two " + "x" * 300 + " end")])
        self.assertNotIn("…", "\n".join(rows))
        self.assertTrue(rows[-1].rstrip().endswith("end"), rows)
        self.assertTrue(rows[0].startswith("decided     line one line two"), rows[0])

    def test_non_ascii_text_is_unchanged(self):
        self.assertIn("café déjà vu — ✓", self.rows([self.note("café déjà vu — ✓")])[0])

    def test_escape_codes_never_reach_the_terminal(self):
        self.assertNotIn("\033", "\n".join(self.rows([self.note("bad \033[2J text")], 80)))

    def test_a_malformed_time_cannot_carry_an_escape_code(self):
        rows = self.rows([self.note("text", at="\x1b[2Jbad")], 80)
        self.assertNotIn("\x1b", "\n".join(rows))

    def test_a_malformed_ref_cannot_carry_an_escape_code(self):
        rows = self.rows([self.note("text", ref="d\x1b[31m")], 80)
        self.assertNotIn("\x1b", "\n".join(rows))

    def test_a_narrow_terminal_still_fits_the_width_and_drops_the_date(self):
        long = " ".join(f"word{number}" for number in range(40))
        for width in (79, 60, 40):
            rows = self.rows([self.note(long)], width)
            for row in rows:
                self.assertLessEqual(render_text.cells(row), width, rows)
            self.assertTrue(rows[0].endswith("d1a2b3c4d"), rows[0])
            self.assertNotIn("Nov", rows[0])
            self.assertNotIn("…", "\n".join(rows))

    def test_wide_characters_wrap_by_terminal_columns(self):
        rows = self.rows([self.note("界" * 80)], 80)
        self.assertGreater(len(rows), 1)
        for row in rows:
            self.assertLessEqual(render_text.cells(row), 80, render_text.cells(row))
        self.assertEqual("".join(rows).count("界"), 80)

    def test_combining_marks_take_no_column(self):
        self.assertEqual(render_text.cells("e\u0301"), 1)


class Status(Store):
    def test_status_rows_carry_the_id_and_there_is_no_quiet_section(self):
        a = FakeSession(self.root, "a", cwd="/work/alpha")
        ref = note_ref("decided", a.ai("tabstop decided: keep sqlite"), 0)
        later = NOW + timedelta(days=30)
        self.read(later)
        text = status.status_view(self.db, ALPHA, later)
        self.assertIn(
            line(None, "decided", "- keep sqlite", ref, "1 Nov", named=False), text.splitlines()
        )
        self.assertNotIn("Quiet", text)

    def test_status_wraps_only_when_given_a_width(self):
        a = FakeSession(self.root, "a", cwd="/work/alpha")
        a.ai("tabstop decided: " + " ".join(f"word{number}" for number in range(40)))
        self.read()
        self.assertEqual(
            sum("word0" in line for line in status.status_view(self.db, ALPHA, NOW).splitlines()),
            1,
        )
        wrapped = status.status_view(self.db, ALPHA, NOW, width=80).splitlines()
        self.assertTrue(all(len(line) <= 80 for line in wrapped if "word" in line))

    def test_the_card_keeps_an_old_decision_and_never_says_quiet(self):
        FakeSession(self.root, "a", cwd="/work/alpha").ai(
            "tabstop decided: keep sqlite, because it works"
        )
        later = NOW + timedelta(days=30)
        self.read(later)
        card = render_card.card(self.db, ALPHA, later)
        self.assertIn("keep sqlite, because it works", card)
        self.assertNotIn("quiet", card)

    def test_no_quiet_anywhere_in_the_code(self):
        self.assertFalse(hasattr(tabstop_view, "QUIET_AFTER"))
        for path in (ROOT / "src" / "tabstop").rglob("*.py"):
            if (
                path.name == "review.py"
                # the review screen's Quiet section and its --json key are not the retired quiet
                # status
            ):
                continue
            self.assertNotRegex(path.read_text(), r"\bQUIET\b|\"quiet\"", path.name)


class Instruction(unittest.TestCase):

    def test_the_short_note_line_comes_right_before_the_writing_rule(self):
        lines = session.NOTE_INSTRUCTION.splitlines()
        keep = next(
            i for i, line in enumerate(lines) if line.startswith("After the type, write one short")
        )
        self.assertTrue(lines[keep + 1].startswith("Name the thing directly."))
        self.assertTrue(
            lines[-2].endswith(
                "Nothing new, no line. Never write a secret, password, token or key."
            )
        )


    def test_old_rows_for_another_project_still_load(self):
        self.assertEqual(parse_line("tabstop[other] state: on the docs", "e1", 0).project, "other")



class Targets(unittest.TestCase):
    def parsed(self, line):
        note = parse_line(line, "e1", 0)
        return note.type, note.text, note.target

    def test_a_full_stop_after_a_was_id_is_not_part_of_it(self):
        self.assertEqual(
            self.parsed("tabstop decided: Sans headings, because they fit, was: d1a2b3c4d."),
            ("decided", "Sans headings, because they fit", "d1a2b3c4d"),
        )
        self.assertEqual(
            self.parsed("tabstop rule: Spaces only, was: r1a2b3c4d!"),
            ("rule", "Spaces only", "r1a2b3c4d"),
        )
        self.assertEqual(
            self.parsed("tabstop open: CSV export, was: o1a2b3c4d?"),
            ("open", "CSV export", "o1a2b3c4d"),
        )
        self.assertEqual(
            self.parsed("tabstop state: On main, was: s1a2b3c4d."),
            ("state", "On main", "s1a2b3c4d"),
        )

    def test_a_full_stop_after_a_done_id_is_not_part_of_it(self):
        self.assertEqual(self.parsed("tabstop done: o1a2b3c4d."), ("done", "", "o1a2b3c4d"))
        self.assertEqual(
            self.parsed("tabstop done: o1a2b3c4d, finished."), ("done", "finished.", "o1a2b3c4d")
        )
        self.assertEqual(
            self.parsed("tabstop done: o1a2b3c4d. The login page is finished."),
            ("done", "The login page is finished.", "o1a2b3c4d"),
        )

    def test_what_already_worked_is_unchanged(self):
        self.assertEqual(
            self.parsed("tabstop decided: Sans, was: d1a2b3c4d"), ("decided", "Sans", "d1a2b3c4d")
        )
        self.assertEqual(
            self.parsed("tabstop done: o1a2b3c4d: finished"), ("done", "finished", "o1a2b3c4d")
        )
        self.assertEqual(
            self.parsed("tabstop done: o1a2b3c4d finished"), ("done", "o1a2b3c4d finished", "")
        )
        self.assertEqual(
            self.parsed("tabstop state: On main, was: not an id."),
            ("state", "On main, was: not an id.", ""),
        )


class Command(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-simplify-cli-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        self.seen = self.dir / "seen.txt"
        self.reply = self.dir / "reply.json"
        claude = bin_dir / "claude"
        claude.write_text(f"""#!{sys.executable}
import json, sys
open({str(self.seen)!r}, "w").write(json.dumps({{"argv": sys.argv[1:], "message": sys.stdin.read()}}))
print(open({str(self.reply)!r}).read())
""")  # noqa: E501
        claude.chmod(0o755)
        self.env = {
            **os.environ,
            "TABSTOP_DB": str(self.dir / "cli.db"),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        }
        fake_seed(self.dir / "cli.db")
        self.env.pop("NO_COLOR", None)
        fake = FakeSession(self.root, "a", cwd="/work/alpha")
        fake.typed("lets use sqlite")
        self.note = note_ref("decided", fake.ai("tabstop decided: use sqlite for the store"), 0)
        FakeSession(self.root, "b", cwd="/work/beta").ai("tabstop decided: beta secret")

    def answer(self, structured, **envelope):
        self.reply.write_text(
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "structured_output": structured,
                    **envelope,
                }
            )
        )

    def run_tabstop(self, *arguments, tty=True):
        command = [sys.executable, str(ROOT / "tabstop.py"), *arguments]
        if not tty:
            return subprocess.run(
                command, text=True, capture_output=True, env=self.env, cwd=self.dir, timeout=60
            )
        leader, follower = pty.openpty()
        self.addCleanup(os.close, leader)
        try:
            return subprocess.run(
                command,
                stdin=follower,
                text=True,
                capture_output=True,
                env=self.env,
                cwd=self.dir,
                timeout=60,
            )
        finally:
            os.close(follower)


    def test_piped_output_has_no_colour(self):
        self.answer({"ids": [self.note]})
        self.assertNotIn("\033", self.run_tabstop("ask", "what do we use", "alpha").stdout)





    def test_an_unknown_project_is_refused_before_any_call(self):
        result = self.run_tabstop("ask", "q", "ghost")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.seen.exists())




class PromptAtEnd(unittest.TestCase):
    def test_no_answer_puts_nothing_was_changed_on_its_own_line(self):
        import io
        from contextlib import redirect_stdout

        from tabstop.cli.commands import edit

        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("")), redirect_stdout(out):
            self.assertFalse(edit.agreed("forget", "the note", yes=False))
        lines = out.getvalue().splitlines()
        self.assertEqual(lines, ["Forget the note? [y/N] ", "Nothing was changed."])


if __name__ == "__main__":
    unittest.main()

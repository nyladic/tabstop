"""Grey and white emphasis: main text bold, secondary text dim, only on a real terminal."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import os
import pty
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.cli import output
from tabstop.render import text as render_text
from test_cli import ROOT
from test_output import Screen, drain_terminal

SGR = re.compile(r"\x1b\[[0-9;]*m")
BOLD, DIM, END = "\x1b[1m", "\x1b[2m", "\x1b[0m"


class Emphasis(Screen):
    def setUp(self):
        super().setUp()
        self.session().ai("tabstop decided: write the launch notes\ntabstop stopped: shipping")


    def test_status_prints_no_folder_path(self):
        out = self.run_tty("status", "alpha")
        self.assertNotIn("/work/alpha", out)



    def test_a_project_name_is_not_dim(self):
        out = self.run_tty()
        self.assertIn(f"{BOLD}alpha{END}", out)

    def test_search_hit_text_is_bold_around_the_match(self):
        self.session("s2", cwd="/work/beta").ai("we picked sqlite for the store")
        out = self.run_tty("search", "sqlite")
        self.assertIn("we picked \x1b[1;33msqlite" + END + " for the store", out)

    def test_the_words_are_the_same_with_or_without_escapes(self):
        shown = SGR.sub("", self.run_tty("status", "alpha"))
        self.assertEqual(shown, SGR.sub("", self.run_tty("status", "alpha", NO_COLOR="1")))

    def test_widths_are_unchanged(self):
        for columns in (50, 80, 120):
            on = self.run_tty("status", "alpha", columns=columns)
            off = self.run_tty("status", "alpha", columns=columns, NO_COLOR="1")
            self.assertEqual(SGR.sub("", on), off)
            self.assertLessEqual(max(len(line) for line in off.splitlines()), columns)

    def test_the_label_and_the_id_are_dim_and_the_text_is_plain(self):
        out = self.run_tty("status", "alpha")
        line = next(line for line in out.splitlines() if "write the launch notes" in line)
        self.assertTrue(line.startswith(f"{DIM}decided{END} "), line)
        self.assertNotIn(BOLD, line)
        self.assertRegex(line, re.escape(DIM) + r"d[0-9a-f]{8}" + re.escape(END))
    def test_labels_are_dim_with_the_padding_outside_the_escape(self):
        out = self.run_tty("status", "alpha")
        for label in ("decided", "now"):
            self.assertRegex(out, r"(?m)^" + re.escape(f"{DIM}{label}{END}") + r" +\S")
    def test_ids_and_days_are_dim(self):
        out = self.run_tty("status", "alpha")
        line = next(line for line in out.splitlines() if "write the launch notes" in line)
        pieces = re.findall(re.escape(DIM) + r"([^\x1b]+)" + re.escape(END), line)
        self.assertEqual(len(pieces), 3, line)  # label, id, day
        self.assertRegex(pieces[1], r"^d[0-9a-f]+\s*$")



class NoEscapes(Screen):
    def setUp(self):
        super().setUp()
        self.session().ai("tabstop decided: write the launch notes")

    def test_piped_output_has_none(self):
        self.assertNotIn("\x1b", self.run_tabstop("status", "alpha", tty=False).stdout)

    def test_no_color_and_dumb_terminal_have_none(self):
        for env in ({"NO_COLOR": "1"}, {"TERM": "dumb"}):
            self.assertNotIn("\x1b", self.run_tty("status", "alpha", **env), env)

    def test_json_on_a_terminal_has_none(self):
        out = self.run_tty("status", "alpha", "--json", "--rich")
        self.assertNotIn("\x1b", out)
        try:
            json.loads(out)
        except json.JSONDecodeError as error:
            self.fail(f"no JSON on the terminal; read {out!r}: {error}")

    def test_hook_output_on_a_terminal_has_none(self):
        subprocess.run([sys.executable, str(ROOT / "tabstop.py"), "read"], env=self.env, timeout=60)
        leader, follower = pty.openpty()
        self.addCleanup(os.close, leader)
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "tabstop.py"), "hook"],
            stdin=subprocess.PIPE,
            stdout=follower,
            env={**self.env, "TERM": "xterm"},
            text=True,
        )
        process.stdin.write(json.dumps({"cwd": "/work/alpha"}))
        process.stdin.close()
        text = drain_terminal(leader, follower, process).decode()
        process.wait(timeout=60)
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as error:
            self.fail(f"the hook printed no JSON on the terminal; read {text!r}: {error}")
        context = payload["hookSpecificOutput"]["additionalContext"]
        self.assertIn("write the launch notes", context)
        self.assertNotIn("\x1b", context)

    def test_the_default_styler_adds_nothing(self):
        self.assertEqual(render_text.plain("main", "text"), "text")


class FakeTerminal(io.StringIO):
    def isatty(self):
        return True


class JsonAndProgress(unittest.TestCase):
    def setUp(self):
        for name in ("NO_COLOR", "TERM"):
            self.addCleanup(self.restore, name, os.environ.get(name))
            os.environ.pop(name, None)
        os.environ["TERM"] = "xterm"
        self.addCleanup(lambda: output.set_json_mode(False))

    @staticmethod
    def restore(name, value):
        os.environ.pop(name, None)
        if value is not None:
            os.environ[name] = value

    def fail_on_terminal(self):
        stream = FakeTerminal()
        with mock.patch.object(sys, "stderr", stream), self.assertRaises(SystemExit):
            output.fail("it broke", "Try again")
        return stream.getvalue()

    def progress_on_terminal(self):
        stream = FakeTerminal()
        with mock.patch.object(sys, "stderr", stream):
            report.show_progress(1, 2)
            report.show_progress(2, 2)
        return stream.getvalue()

    def test_a_failure_on_a_terminal_is_plain_sentences_with_no_prefix(self):
        self.assertEqual(self.fail_on_terminal(), "it broke. Try again\n")

    def test_a_failure_after_json_is_parsed_has_no_escape(self):
        output.set_json_mode(True)
        self.assertEqual(self.fail_on_terminal(), "it broke. Try again\n")



    def test_a_failed_json_command_has_no_escape_on_either_stream(self):
        leader, follower = pty.openpty()
        self.addCleanup(os.close, leader)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        process = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "tabstop.py"),
                "status",
                "--json",
                "--rich",
                "--with-unclear",
            ],
            stdout=follower,
            stderr=follower,
            env={**os.environ, "TERM": "xterm", "TABSTOP_DB": str(Path(scratch.name) / "t.db")},
        )
        output = drain_terminal(leader, follower, process)
        self.assertEqual(process.wait(timeout=60), 2)
        self.assertNotIn(b"\x1b", output)



if __name__ == "__main__":
    unittest.main()

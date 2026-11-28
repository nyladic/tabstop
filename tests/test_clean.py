"""Clean rows and --json: a row starts at column 0 and never repeats its heading, and --json shows
what the text shows."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import CliTest

LABELS = re.compile(r"^(Decision|Status|Open item|Pending|Rule|Done)\b")
JSON_COMMANDS = (
    [],
    ["status", "alpha"],
    ["search", "pineapple"],
)
NOTE_KEYS = {"id", "type", "text", "day", "at", "project"}


def rich(arguments):
    """status, search and show print the contract's documents unless asked for the fuller object."""
    return ("--rich",) if list(arguments[:1]) in (["status"], ["search"], ["show"]) else ()


def unquoted(lines):
    """Quoted messages without the ID each one names after it."""
    import re

    return [re.sub(r" \([^ ()]+\)$", "", line) for line in lines]


class Clean(CliTest):
    def fill(self):
        a = self.session("a", "/work/alpha")
        a.typed("the secret word is pineapple")
        a.ai(
            "tabstop stopped: porting the store\n"
            "tabstop decided: use sqlite for the store, because you asked for it\n"
            "tabstop rule: no new dependencies\ntabstop todo: write tests for GET /health"
        )
        b = self.session("b", "/work/beta")
        b.ai("tabstop todo: ship the beta\ntabstop decided: pick the beta colour")
        self.run_tabstop("status", "alpha")

    def text_of(self, *arguments):
        result = self.run_tabstop(*arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def data_of(self, *arguments):
        result = self.run_tabstop(*arguments, "--json", *rich(arguments))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def notes_in(self, data):
        found = []

        def walk(value):
            if isinstance(value, dict):
                if set(value) >= NOTE_KEYS:
                    found.append(value)
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk(data)
        return found








class Json(Clean):
    def test_each_command_prints_one_object_with_version_1(self):
        self.fill()
        for arguments in JSON_COMMANDS:
            result = self.run_tabstop(*arguments, "--json", *rich(arguments))
            self.assertEqual(result.returncode, 0, (arguments, result.stderr))
            data = json.loads(result.stdout)
            self.assertEqual(data["version"], 1, arguments)
            self.assertEqual(result.stdout.count("\n"), 1, arguments)





    def test_errors_go_to_stderr_and_stdout_stays_empty(self):
        self.fill()
        for arguments in (
            ["status", "nosuchproject"],
        ):
            result = self.run_tabstop(*arguments, "--json", *rich(arguments))
            self.assertNotEqual(result.returncode, 0, arguments)
            self.assertEqual(result.stdout, "", arguments)
            self.assertTrue(result.stderr, arguments)





    def test_commands_without_json_refuse_it(self):
        result = self.run_tabstop("install", "--json", tty=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_status_json_carries_problems_activity_and_messages_like_the_text(self):
        a = self.session("a", "/work/alpha")
        a.ai("tabstop decided: serif headings")
        self.run_tabstop("status", "alpha")
        old = (
            self.run_tabstop("pending", "--json")
            and self.notes_in(self.data_of("status", "alpha"))[0]["id"]
        )
        a.ai(f"tabstop decided: sans headings, was: {old}")
        self.session("b", "/work/alpha").ai(f"tabstop decided: mono headings, was: {old}")
        a.typed("keep the headings plain")
        text, data = self.text_of("status", "alpha", "--all"), self.data_of("status", "alpha")
        problems = [line for line in text.splitlines() if re.match(r"^problem +\S", line)]
        self.assertTrue(problems, text)
        self.assertEqual(len(data["problems"]), len(problems))
        for found, line in zip(data["problems"], problems):
            self.assertEqual(found["kind"], "conflict")
            self.assertIn("neither wins", line)
        # only decisions, no stopped note, so the line counts from the newest note and says so
        self.assertTrue(data["activity"].startswith("1 message from you since the newest note"))
        self.assertIn("1 message from you since the newest note", text)
        self.assertIn(
            "keep the headings plain", unquoted(data["messages"])
        )  # the person's last words stay in --json; the screen leaves them out


    def test_search_json_text_is_cut_like_the_text(self):
        self.session("a").typed("pineapple " + "word " * 100)
        shown = self.text_of("search", "pineapple").splitlines()[2]
        hit = self.data_of("search", "pineapple")["results"][0]
        self.assertEqual(hit["text"], "pineapple " + "word " * 99 + "word")  # the JSON keeps it all
        self.assertTrue(
            hit["excerpt"].startswith("pineapple word") and hit["excerpt"].endswith("…")
        )
        self.assertLessEqual(len(hit["excerpt"]), 340)
        self.assertIn("pineapple word", shown)




if __name__ == "__main__":
    unittest.main()

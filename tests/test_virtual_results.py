"""A Bash result with empty content takes its output from the entry's toolUseResult.

Claude Code's Code Mode writes each inner call as a normal tool_use/tool_result pair marked
isVirtual, and a passing one carries no content: the output is only in toolUseResult.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import tempfile
import unittest
from pathlib import Path

from tabstop.core import testparse
from tabstop.ingest import transcript

COMMAND = 'python3 -m unittest test_calc && git commit -am "fix add"'
OK = ".\n" + "-" * 70 + "\nRan 1 test in 0s\n\nOK"


def lines(content, result=None, error=False):
    call = {
        "type": "assistant",
        "uuid": "a1",
        "timestamp": "2026-01-01T00:00:00.000Z",
        "cwd": "/work/proj",
        "message": {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "repl_1", "name": "Bash", "input": {"command": COMMAND}}
            ],
        },
        "isVirtual": True,
    }
    answer = {
        "type": "user",
        "uuid": "u1",
        "timestamp": "2026-01-01T00:00:01.000Z",
        "cwd": "/work/proj",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "repl_1",
                    "content": content,
                    "is_error": error,
                }
            ],
        },
        "isVirtual": True,
    }
    if result is not None:
        answer["toolUseResult"] = result
    return "\n".join(json.dumps(line) for line in (call, answer)) + "\n"


class VirtualResults(unittest.TestCase):
    def results(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "s.jsonl")
            path.write_text(text)
            scan = transcript.scan_claude(path, root="/work/proj", here="/work/proj")
        self.assertEqual(len(scan.calls), 1)
        call = testparse.recognise(COMMAND)
        return [testparse.judge(call, r.is_error, r.text) for r in scan.results], scan

    def test_empty_content_reads_the_output_from_tool_use_result(self):
        verdicts, _ = self.results(lines("", {"stdout": OK, "stderr": ""}))
        self.assertEqual(verdicts, ["output says passed"])

    def test_a_commit_sha_is_read_from_the_same_output(self):
        committed = OK + "\n[master 1234567] fix add\n 1 file changed"
        _, scan = self.results(lines("", {"stdout": committed, "stderr": ""}))
        self.assertEqual(list(scan.runs.commits.values()), ["1234567"])

    def test_a_sha_in_non_empty_content_wins(self):
        _, scan = self.results(
            lines("[master 2222222] x", {"stdout": "[master 3333333] y", "stderr": ""})
        )
        self.assertEqual(list(scan.runs.commits.values()), ["2222222"])

    def test_stderr_is_appended_after_stdout(self):
        _, scan = self.results(lines("", {"stdout": "out", "stderr": "err"}))
        self.assertEqual(scan.results[0].text, "out\nerr")

    def test_non_empty_content_is_never_replaced(self):
        _, scan = self.results(lines("Exit code 1\nFAILED", {"stdout": OK, "stderr": ""}, True))
        self.assertEqual(scan.results[0].text, "Exit code 1\nFAILED")

    def test_empty_content_and_no_result_stays_unclear(self):
        verdicts, _ = self.results(lines(""))
        self.assertEqual(verdicts, ["unclear"])

    def test_a_result_that_is_not_an_object_is_ignored(self):
        verdicts, _ = self.results(lines("", "text"))
        self.assertEqual(verdicts, ["unclear"])

    def test_non_string_output_is_ignored(self):
        verdicts, _ = self.results(lines("", {"stdout": 5, "stderr": None}))
        self.assertEqual(verdicts, ["unclear"])


if __name__ == "__main__":
    unittest.main()

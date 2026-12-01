"""A transcript line that cannot be settled adds nothing to the scan. Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import tempfile
import unittest
from pathlib import Path

from tabstop.ingest.transcript import scan_claude


def line(**more):
    entry = {"timestamp": "2026-11-01T10:00:00Z", "sessionId": "s1"}
    entry.update(more)
    return json.dumps(entry) + "\n"


class LineAtomic(unittest.TestCase):
    def scan(self, *lines):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s1.jsonl"
            path.write_text("".join(lines))
            return scan_claude(path)

    def test_a_rejected_line_leaves_no_trace_in_the_scan(self):
        good = line(
            type="user",
            uuid="u1",
            cwd="/work/alpha",
            message={"role": "user", "content": "hello there"},
        )
        bad = line(
            type="assistant",
            uuid="a1",
            cwd="/work/beta",
            timestamp="2026-11-01T10:05:00Z",
            message={"role": "assistant", "content": 5},  # a number where blocks belong
        )
        alone = self.scan(good)
        both = self.scan(good, bad)
        self.assertEqual(both.error, "")
        self.assertEqual(both.settled, len((good + bad).encode()))
        for name in ("folder", "root", "here", "turn", "first_at", "events", "work", "calls"):
            with self.subTest(name=name):
                self.assertEqual(getattr(both, name), getattr(alone, name))
        for name in ("first_at", "last_at", "first_ref", "first_cwd", "turns", "edits"):
            with self.subTest(name=name):
                self.assertEqual(getattr(both.runs, name), getattr(alone.runs, name))


if __name__ == "__main__":
    unittest.main()

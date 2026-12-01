"""JSON nested deeper than Python parses is a bad line like any other, never a crash.
Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest

import test_codex as codex_tests
from readlib import Case, new
from test_cli import CliTest

DEEP = "[" * 200000 + "]" * 200000


class Helper(unittest.TestCase):
    def test_every_parse_fault_is_one_answer(self):
        from tabstop.core import jsontext

        for name, data in (
            ("deep", DEEP),
            ("syntax", "{not json"),
            ("bytes", b"\xff\xfe\x00"),
            ("empty", ""),
        ):
            with self.subTest(name), self.assertRaises(jsontext.BadJSON):
                jsontext.loads(data)
        self.assertEqual(jsontext.loads(b'{"a": [1]}'), {"a": [1]})


class Transcripts(Case):
    legacy = False

    @new
    def test_a_deeply_nested_claude_line_is_skipped(self):
        from tabstop.ingest import transcript

        fake = self.session("deep1")
        fake.typed("a first prompt")
        fake.raw(DEEP.encode() + b"\n")
        fake.typed("a second prompt")
        scan = transcript.scan_claude(fake.path)
        self.assertEqual(scan.error, "")
        self.assertEqual(scan.settled, fake.path.stat().st_size, "the scan went to the end")
        self.read()
        row = self.db.execute("SELECT error FROM sources WHERE path = ?", (str(fake.path),))
        self.assertFalse(row.fetchone()[0], "the file is not marked in error")
        texts = [row[0] for row in self.db.execute("SELECT text FROM event_rows")]
        self.assertTrue(any("second prompt" in text for text in texts))


class CodexTranscripts(codex_tests.CodexCase):
    def test_a_deeply_nested_codex_line_is_survived(self):
        path = codex_tests.cf.standard(self.home, 1, self.cwd)
        path.write_bytes(path.read_bytes() + DEEP.encode() + b"\n")
        self.register()
        self.read()
        self.assertIsNotNone(self.source(path))
        self.assertNotIn("could not store it", self.source(path)["error"] or "")


class Commands(CliTest):
    def test_status_runs_after_a_nested_claude_line(self):
        fake = self.session("deep2")
        fake.typed("a first prompt")
        fake.raw(DEEP.encode() + b"\n")
        for command in (("read",), ()):
            result = self.run_tabstop(*command)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_install_refuses_a_deeply_nested_settings_file(self):
        proj = self.dir / "proj"
        settings = proj / ".claude" / "settings.local.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(DEEP)
        result = self.run_tabstop("install", str(proj), tty=True)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("left alone", " ".join(result.stderr.split()))
        self.assertEqual(settings.read_text(), DEEP)

    def test_a_hook_stays_quiet_on_deeply_nested_stdin(self):
        for name in ("hook", "prompt", "stop"):
            with self.subTest(name):
                result = self.run_tabstop(name, stdin=DEEP)
                broken = self.run_tabstop(name, stdin="{not json")
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stdout, broken.stdout)
                self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()

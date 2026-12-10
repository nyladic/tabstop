"""A terminal turns each line end into CR LF, and the text read back has plain line ends only."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import unittest

from test_output import drain_terminal, terminal_text


class TerminalText(unittest.TestCase):
    def test_a_line_end_split_across_reads_is_one_line_end(self):
        chunks = [b"first\r", b"\nsecond\r\n", b"third"]
        self.assertEqual(terminal_text(b"".join(chunks)), "first\nsecond\nthird")

    def test_a_carriage_return_doubled_by_the_terminal_is_dropped(self):
        self.assertEqual(terminal_text(b"date\r\r\n   them\r\n"), "date\n   them\n")

    def test_a_lone_carriage_return_inside_a_line_is_kept(self):
        self.assertEqual(terminal_text(b"50%\rdone\r\n"), "50%\rdone\n")

    def test_a_multibyte_character_split_across_reads_is_whole(self):
        raw = "naïve\r\n".encode()
        self.assertEqual(terminal_text(raw[:3] + raw[3:]), "naïve\n")

    def test_the_drain_reads_a_child_that_writes_in_pieces(self):
        import os
        import pty
        import subprocess
        import sys

        leader, follower = pty.openpty()
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.write('a\\r\\nb\\n'); sys.stdout.flush()",
            ],
            stdout=follower,
        )
        raw = drain_terminal(leader, follower, child, timeout=15)
        os.close(leader)
        child.wait()
        self.assertEqual(terminal_text(raw), "a\nb\n")


if __name__ == "__main__":
    unittest.main()

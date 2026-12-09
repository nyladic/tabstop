"""The terminal helper of the sync tests answers a prompt after it is printed, as a person does.

macOS discards input that is waiting when a program changes terminal modes, so input written before
the child reads is lost there. The child below does the same on any system: it clears waiting input
each time it asks, as it hides the typing."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import os
import sys
import unittest

import synckit

ASKS = r"""
import sys, termios
for prompt in ("Passphrase? ", "Again? "):
    sys.stderr.write(prompt)
    sys.stderr.flush()
    now = termios.tcgetattr(0)
    hidden = list(now)
    hidden[3] &= ~termios.ECHO
    termios.tcsetattr(0, termios.TCSAFLUSH, hidden)
    print(sys.stdin.readline().rstrip("\r\n"), flush=True)
    termios.tcsetattr(0, termios.TCSAFLUSH, now)
"""

STALLS = "import time; time.sleep(60)"


class PromptConversation(unittest.TestCase):
    def test_each_answer_follows_its_own_prompt(self):
        done = synckit.pty_run(
            [sys.executable, "-c", ASKS], "first-secret\nsecond-secret\n", os.environ, None, 15
        )
        self.assertEqual(done.stdout.split(), ["first-secret", "second-secret"])
        self.assertEqual(done.stderr, "Passphrase? Again? ")

    def test_a_typed_secret_is_not_echoed_to_the_terminal(self):
        done = synckit.pty_run(
            [sys.executable, "-c", ASKS], "first-secret\nsecond-secret\n", os.environ, None, 15
        )
        self.assertNotIn("first-secret", done.terminal)
        self.assertNotIn("second-secret", done.terminal)

    def test_a_child_that_never_asks_fails_at_the_deadline(self):
        with self.assertRaises(synckit.subprocess.TimeoutExpired):
            synckit.pty_run([sys.executable, "-c", STALLS], "x\n", os.environ, None, 2)


if __name__ == "__main__":
    unittest.main()

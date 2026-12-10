"""The passphrase reader puts terminal echo back even when showing its prompt fails."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import os
import pty
import sys
import termios
import unittest
from unittest import mock

from tabstop.cli.commands import transfer


class EchoRestored(unittest.TestCase):
    def test_a_failed_prompt_leaves_echo_on(self):
        leader, follower = pty.openpty()
        self.addCleanup(os.close, leader)
        stream = os.fdopen(follower, "r")
        self.addCleanup(stream.close)
        self.assertTrue(termios.tcgetattr(follower)[3] & termios.ECHO)

        broken = mock.Mock(side_effect=BrokenPipeError)
        with (
            mock.patch.object(sys, "stdin", stream),
            mock.patch.object(transfer.emit, "err", broken),
            self.assertRaises(BrokenPipeError),
        ):
            transfer.read_secret("Passphrase? ")
        self.assertTrue(termios.tcgetattr(follower)[3] & termios.ECHO)


if __name__ == "__main__":
    unittest.main()

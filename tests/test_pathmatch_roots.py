"""The matcher recognizes a fixed set of root spellings and never asks the disk for more."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tabstop.core import pathmatch

TOKEN = "<T>"


class FixedSpellings(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.real = self.tmp / "real"
        self.real.mkdir()
        self.link = self.tmp / "link"
        os.symlink(self.real, self.link)

    def test_a_spelling_in_the_list_is_swapped_and_an_unlisted_link_is_not(self):
        text = f"a {self.real}/x b {self.link}/y"
        self.assertEqual(
            pathmatch.swap(text, [str(self.real)], TOKEN), f"a {TOKEN}/x b {self.link}/y"
        )
        both = pathmatch.swap(text, [str(self.real), str(self.link)], TOKEN)
        self.assertEqual(both, f"a {TOKEN}/x b {TOKEN}/y")

    def test_the_matcher_never_asks_the_filesystem(self):
        text = " ".join(f"/q{n}/a/b/c/d/e/f/g/h/i/j/k/l/m/n" for n in range(500))
        with (
            mock.patch("os.path.realpath", side_effect=AssertionError("walked")),
            mock.patch("os.lstat", side_effect=AssertionError("walked")),
        ):
            self.assertEqual(pathmatch.swap(text, [str(self.real)], TOKEN), text)

    def test_the_old_link_walk_is_gone(self):
        for name in ("links_into", "LOOK_AT", "_TOKEN"):
            self.assertFalse(hasattr(pathmatch, name), name)


if __name__ == "__main__":
    unittest.main()

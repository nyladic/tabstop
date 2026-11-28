"""A repository's root is asked of the filesystem fresh at the start of each read pass."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tabstop.core import projects
from tabstop.ingest import runscan


class StaleRoots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        for cached in (projects.git_root, runscan.top_of):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)

    def test_a_folder_that_becomes_a_repository_is_one_in_the_next_pass(self):
        folder = str(Path(self.root, "later"))
        os.mkdir(folder)
        with projects.one_read():
            self.assertEqual(projects.git_root(folder), "")
            self.assertEqual(runscan.top_of(folder), "")
        os.mkdir(os.path.join(folder, ".git"))
        with projects.one_read():
            self.assertEqual(projects.git_root(folder), folder)
            self.assertEqual(runscan.top_of(folder), folder)

    def test_a_folder_that_stops_being_a_repository_is_not_one_in_the_next_pass(self):
        folder = str(Path(self.root, "gone"))
        os.makedirs(os.path.join(folder, ".git"))
        with projects.one_read():
            self.assertEqual(projects.git_root(folder), folder)
            self.assertEqual(runscan.top_of(folder), folder)
        os.rmdir(os.path.join(folder, ".git"))
        with projects.one_read():
            self.assertEqual(projects.git_root(folder), "")
            self.assertEqual(runscan.top_of(folder), "")

    def test_a_moved_repository_is_found_at_its_new_place_in_the_next_pass(self):
        old, new = str(Path(self.root, "old")), str(Path(self.root, "new"))
        os.makedirs(os.path.join(old, ".git"))
        with projects.one_read():
            self.assertEqual(projects.git_root(old), old)
        os.rename(old, new)
        with projects.one_read():
            self.assertEqual(projects.git_root(old), "")
            self.assertEqual(projects.git_root(new), new)

    def test_one_pass_asks_the_filesystem_once_per_folder(self):
        folder = str(Path(self.root, "once"))
        os.makedirs(os.path.join(folder, ".git"))
        with projects.one_read():
            self.assertEqual(projects.git_root(folder), folder)
            os.rmdir(os.path.join(folder, ".git"))
            self.assertEqual(projects.git_root(folder), folder)  # same pass, same answer




if __name__ == "__main__":
    unittest.main()

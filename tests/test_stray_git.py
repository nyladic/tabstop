"""A repository that is the home folder, the filesystem root or a top-level temp folder is no
project: its folders file nothing, install refuses with one line, and status says so."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

from tabstop.cli import target
from tabstop.core import projects
from test_cli import CliTest


class StrayGit(CliTest):
    def setUp(self):
        super().setUp()
        self.home = self.dir / "home"
        self.folder = self.home / "work" / "app"
        self.folder.mkdir(parents=True)
        (self.home / ".git").mkdir()  # the stray: a repository that is the whole home folder
        self.env["HOME"] = str(self.home)
        patch = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_line_under_a_stray_home_repository_has_no_project(self):
        self.assertEqual(projects.attribute(str(self.folder), ""), "")
        self.assertEqual(projects.attribute(str(self.folder), "/srv/shop"), "/srv/shop")

    def test_a_real_repository_below_the_stray_one_is_still_a_project(self):
        own = self.home / "work" / "own"  # not asked about before: the repository lookup is cached
        (own / ".git").mkdir(parents=True)
        self.assertEqual(projects.attribute(str(own), ""), str(own.resolve()))
        self.assertEqual(projects.stray_git(str(own)), "")

    def test_the_filesystem_root_and_top_level_temp_folders_are_broad(self):
        for place in ("/", "/tmp", "/var/tmp", "/dev/shm"):
            self.assertIn(os.path.realpath(place), projects.broad_places())

    def test_the_per_user_temp_folder_on_macos_is_broad_and_project_root_ignores_a_stray(self):
        temp = "/private/var/folders/ab/cd/T"
        with mock.patch("tempfile.gettempdir", return_value=temp):
            projects._broad.cache_clear()
            self.assertIn(os.path.realpath(temp), projects.broad_places())
        projects._broad.cache_clear()
        self.assertEqual(projects.project_root(str(self.folder)), str(self.folder.resolve()))

    def test_install_refuses_a_folder_under_a_stray_repository_in_one_plain_line(self):
        reason = target.refuse_target(str(self.folder), dev=True)
        self.assertIn("stray repository", reason)
        self.assertIn(".git", reason)
        self.assertEqual(len(reason.splitlines()), 1)
        done = self.run_tabstop("install", str(self.folder), tty=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("stray repository", " ".join((done.stdout + done.stderr).split()))

    def test_status_names_the_folder_and_the_stray_git(self):
        done = self.run_tabstop("status", cwd=self.folder)
        said = " ".join((done.stdout + done.stderr).split())
        self.assertIn("sits under a stray repository", said)
        self.assertIn("/.git", said)


if __name__ == "__main__":
    unittest.main()

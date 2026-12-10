"""A git worktree pointer may be relative (git 2.48 `worktree.useRelativePaths`): it names its
target from the folder of the file that holds it, never from the process's folder."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import os
import tempfile
import unittest
from pathlib import Path

from tabstop.core import projects


class RelativePointers(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="rw")))
        self.main, self.tree = self.tmp / "main", self.tmp / "w2"
        (self.main / ".git" / "worktrees" / "w2").mkdir(parents=True)
        self.tree.mkdir()
        (self.tree / ".git").write_text("gitdir: ../main/.git/worktrees/w2\n")
        (self.main / ".git" / "worktrees" / "w2" / "gitdir").write_text("../../../../w2/.git\n")
        self.here = os.getcwd()
        self.elsewhere = tempfile.mkdtemp(prefix="cwd")
        os.chdir(self.elsewhere)
        projects.git_root.cache_clear()

    def tearDown(self):
        os.chdir(self.here)
        projects.git_root.cache_clear()

    def test_the_worktree_belongs_to_its_main_repository(self):
        self.assertEqual(projects.git_root(str(self.tree)), str(self.main))
        self.assertEqual(projects.Facts().git_root(str(self.tree)), str(self.main))

    def test_the_main_repository_lists_the_worktree(self):
        self.assertEqual(projects.worktrees(str(self.main)), [str(self.tree)])

    def test_an_absolute_pointer_is_unchanged(self):
        (self.tree / ".git").write_text(f"gitdir: {self.main}/.git/worktrees/w2\n")
        projects.git_root.cache_clear()
        self.assertEqual(projects.git_root(str(self.tree)), str(self.main))


if __name__ == "__main__":
    unittest.main()

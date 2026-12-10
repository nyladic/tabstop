"""The suite does not depend on the machine it runs on.

tests/clock.py gives a run one root of its own, outside HOME and outside any git repository, with a
clean HOME and TMPDIR inside it. These tests start the harness where the machine is at its worst:
TMPDIR under HOME, HOME inside a git repository, and a .git in a parent folder.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

PROBE = """
import os, sys
sys.path.insert(0, sys.argv[1])
import clock  # noqa: F401
home, tmp = os.path.realpath(os.environ["HOME"]), os.path.realpath(os.environ["TMPDIR"])
walk, repos = tmp, []
while True:
    if os.path.lexists(os.path.join(walk, ".git")):
        repos.append(walk)
    if walk == os.path.dirname(walk):
        break
    walk = os.path.dirname(walk)
ceiling = os.environ.get("GIT_CEILING_DIRECTORIES")
print(os.environ["TABSTOP_TEST_SANDBOX"], home, tmp, repos, ceiling)
"""

PLANTED = """
import os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import clock
sys.path.insert(0, sys.argv[2])
from tabstop.core import gitrun
root = os.path.join(sys.argv[3], "sandbox")  # under a folder with a planted repository
os.makedirs(root)
os.environ["GIT_CEILING_DIRECTORIES"] = clock.git_ceilings(root, os.environ["HOME"])
shown = subprocess.run(
    ["git", "rev-parse", "--show-toplevel"],
    cwd=root,
    capture_output=True,
    text=True,
    env=gitrun.clean_environment(),  # as the product runs git
)
print(shown.returncode, gitrun.owns_repository(root), os.environ["GIT_CEILING_DIRECTORIES"])
"""


class HostileEnvironment(unittest.TestCase):
    def setUp(self):
        base = os.path.realpath(tempfile.mkdtemp(prefix="hostile-"))
        self.addCleanup(shutil.rmtree, base, True)
        # a repository above everything, a HOME inside it, and a TMPDIR under that HOME
        (Path(base) / ".git").mkdir()
        home = Path(base) / "home"
        (home / "tmp").mkdir(parents=True)
        (home / ".git").mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "TMPDIR": str(home / "tmp"),
            "LANG": "C.UTF-8",
        }
        self.base, self.home = base, home

    def run_python(self, *arguments, timeout=600):
        return subprocess.run(
            [sys.executable, *arguments],
            env=self.env,
            cwd=self.home,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def test_the_run_gets_a_root_outside_home_and_outside_any_repository(self):
        done = self.run_python("-c", PROBE, str(HERE))
        self.assertEqual(done.returncode, 0, done.stderr)
        root, _home, tmp, _repos, ceiling = done.stdout.split(maxsplit=4)
        self.assertEqual(tmp, root)
        self.assertFalse(root.startswith(self.base + os.sep))

        self.assertFalse(tmp.startswith(os.path.realpath(self.env["HOME"]) + os.sep))
        self.assertIn(os.path.dirname(root), ceiling.strip().split(os.pathsep))

    def test_a_given_tmpdir_holds_the_test_root(self):
        given = os.path.realpath(tempfile.mkdtemp(prefix="given-", dir=os.environ["TMPDIR"]))
        self.addCleanup(shutil.rmtree, given, True)
        self.env["TMPDIR"] = given
        home = os.path.realpath(tempfile.mkdtemp(prefix="home-"))  # beside it, not inside
        self.addCleanup(shutil.rmtree, home, True)
        self.env["HOME"] = home
        done = subprocess.run(
            [sys.executable, "-c", PROBE, str(HERE)],
            env=self.env,
            cwd=given,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        root = done.stdout.split(maxsplit=1)[0]
        self.assertTrue(root.startswith(given + os.sep), (root, given))

    def test_a_long_tmpdir_behind_a_link_into_a_protected_tree_is_not_the_base(self):
        # macOS: TMPDIR is /var/folders/../T, a link into /private/var, a tree the product refuses
        # as a system folder. HOME and TMPDIR sit beside each other there. The run must put its
        # root and its HOME together in one short real base outside that tree. /dev/shm is a
        # protected tree on Linux that a person can write.
        if not os.access("/dev/shm", os.W_OK):
            self.skipTest("no writable protected tree here")
        real = os.path.realpath(tempfile.mkdtemp(prefix="var-", dir="/dev/shm"))
        self.addCleanup(shutil.rmtree, real, True)
        deep = Path(real) / "folders" / "zz" / "abcdefghijklmnopqrstuvwxyz0123456789"
        (deep / "T").mkdir(parents=True)
        (deep / "H").mkdir()
        link = Path(self.base) / "var"
        link.symlink_to(real)
        seen = link / "folders" / "zz" / "abcdefghijklmnopqrstuvwxyz0123456789"
        self.env["TMPDIR"] = str(seen / "T")
        self.env["HOME"] = str(seen / "H")
        done = self.run_python("-c", PROBE, str(HERE))
        self.assertEqual(done.returncode, 0, done.stderr)
        root, home, tmp, _repos, _ceiling = done.stdout.split(maxsplit=4)
        self.assertEqual(tmp, root)
        for folder in (root, home):
            self.assertFalse(folder.startswith(("/dev/", real)), folder)
        self.assertEqual(os.path.dirname(root), os.path.dirname(home))
        self.assertLessEqual(len(root), 24, root)

    def test_a_repository_planted_directly_above_a_test_root_is_not_found(self):
        stray = Path(self.base) / "stray"  # stands for a /tmp/.git made while the suite runs
        stray.mkdir()
        subprocess.run(
            ["git", "init", "-q", str(stray)], check=True, env={**os.environ, "HOME": self.base}
        )
        done = self.run_python("-c", PLANTED, str(HERE), str(HERE.parent / "src"), str(stray))
        self.assertEqual(done.returncode, 0, done.stderr)
        code, owned, _ceilings = done.stdout.split(maxsplit=2)
        self.assertNotEqual(code, "0")
        self.assertEqual(owned, "False")

    def test_a_sample_of_the_suite_passes_there(self):
        done = self.run_python(
            str(HERE / "tagrun.py"), "all", "test_show", "test_chain", "test_prego"
        )
        self.assertEqual(done.returncode, 0, done.stdout[-1500:] + done.stderr[-500:])
        self.assertIn("failures 0, errors 0", done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()

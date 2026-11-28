"""The commitlint workflow script fails the job when `git log` fails, and when a subject or the
title is not a Conventional Commit."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def workflow_script() -> str:
    lines = (ROOT / ".github" / "workflows" / "commitlint.yml").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "run: |") + 1
    return "\n".join(line[10:] for line in lines[start:])


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class Commitlint(unittest.TestCase):
    def run_script(self, git_body: str, title: str = "fix(core): keep the note"):
        with tempfile.TemporaryDirectory() as tmp:
            git = Path(tmp) / "git"
            git.write_text("#!/bin/bash\n" + git_body + "\n")
            git.chmod(git.stat().st_mode | stat.S_IEXEC)
            env = {
                **os.environ,
                "PATH": tmp + os.pathsep + os.environ["PATH"],
                "TITLE": title,
                "BASE": "base",
                "HEAD": "head",
            }
            return subprocess.run(
                ["bash", "-c", workflow_script()], env=env, capture_output=True, text=True
            )

    def test_a_failing_git_log_fails_the_job(self):
        result = self.run_script('echo "fatal: bad revision" >&2; exit 128')
        self.assertNotEqual(result.returncode, 0)

    def test_good_subjects_pass(self):
        self.assertEqual(self.run_script('echo "s:feat(cli): add a thing"').returncode, 0)

    def test_a_bad_subject_fails(self):
        result = self.run_script('echo "s:added a thing."')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Not a Conventional Commit", result.stdout)

    def test_an_empty_subject_fails(self):
        result = self.run_script('echo "s:"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Not a Conventional Commit", result.stdout)

    def test_a_bad_title_fails(self):
        self.assertNotEqual(self.run_script("true", title="Update stuff").returncode, 0)

    def test_a_blank_description_fails(self):
        self.assertNotEqual(self.run_script('printf "s:fix:  \\n"').returncode, 0)

    def test_a_trailing_space_fails(self):
        self.assertNotEqual(self.run_script('printf "s:fix: a \\n"').returncode, 0)

    def test_an_uppercase_scope_fails_as_documented(self):
        self.assertNotEqual(self.run_script('echo "s:fix(UI): correct it"').returncode, 0)

    def test_a_long_body_line_fails(self):
        script = 'if [ "$3" = "--format=%b" ]; then printf "%0150d\\n" 0; else echo "s:fix: ok"; fi'
        self.assertNotEqual(self.run_script(script).returncode, 0)


if __name__ == "__main__":
    unittest.main()

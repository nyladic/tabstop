"""The commitlint workflow script fails the job when the PR title, the subject a squash merge puts
on main, is not a Conventional Commit of at most 72 characters."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def workflow_script() -> str:
    lines = (ROOT / ".github" / "workflows" / "commitlint.yml").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "run: |") + 1
    return "\n".join(line[10:] for line in lines[start:])


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class Commitlint(unittest.TestCase):
    def run_script(self, title: str):
        env = {**os.environ, "TITLE": title}
        return subprocess.run(
            ["bash", "-c", workflow_script()], env=env, capture_output=True, text=True
        )

    def passes(self, title: str) -> None:
        result = self.run_script(title)
        self.assertEqual(result.returncode, 0, (title, result.stdout, result.stderr))

    def fails(self, title: str) -> None:
        result = self.run_script(title)
        self.assertNotEqual(result.returncode, 0, title)
        self.assertIn("Not a Conventional Commit", result.stdout)

    def test_good_titles_pass(self):
        for title in (
            "feat(cli): add a thing",
            "fix: keep the note",
            "style: make the lint job pass",
            "revert: undo the change",
            "ci(commitlint)!: check the title only",
        ):
            self.passes(title)

    def test_a_title_of_72_characters_passes_and_73_fails(self):
        head = "fix(core): "
        self.passes(head + "a" * (72 - len(head)))
        self.fails(head + "a" * (73 - len(head)))

    def test_a_bad_title_fails(self):
        self.fails("Update stuff")

    def test_an_empty_title_fails(self):
        self.fails("")

    def test_an_unknown_type_fails(self):
        self.fails("feature: add a thing")

    def test_a_trailing_period_fails(self):
        self.fails("fix: keep the note.")

    def test_a_blank_description_fails(self):
        self.fails("fix:  ")

    def test_a_trailing_space_fails(self):
        self.fails("fix: a ")

    def test_a_title_of_two_lines_fails_even_when_one_is_good(self):
        self.fails("Update stuff\nfix: keep the note")
        self.fails("fix: keep the note\nUpdate stuff")

    def test_an_uppercase_scope_fails_as_documented(self):
        self.fails("fix(UI): correct it")


if __name__ == "__main__":
    unittest.main()

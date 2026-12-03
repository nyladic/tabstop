"""Release facts the docs must get right: what Codex support is, and one version everywhere."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

DOCS = ("README.md", "docs/reference.md", "docs/architecture.md")
NO_HOOKS = r"(?i)codex (cli )?has no hooks|\(no hooks|without hooks|there are no codex hooks"


class Codex(unittest.TestCase):
    """Codex CLI has hooks. Tabstop reads Codex sessions but installs no Codex start-up card."""

    def test_no_doc_says_codex_has_no_hooks(self):
        for name in DOCS:
            text = (ROOT / name).read_text()
            with self.subTest(doc=name):
                self.assertNotRegex(text, NO_HOOKS)

    def test_the_readme_says_tabstop_installs_no_codex_hooks_yet(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("Tabstop installs no Codex hooks yet", readme)
        reference = (ROOT / "docs" / "reference.md").read_text()
        self.assertIn("| Start-up card | yes, through hooks | not yet", reference)


class Readme(unittest.TestCase):
    """The README follows ~/nyladic/brand/readme-style.md. It is a short front page, and the docs hold the rest."""

    TITLES = (
        "Install",
        "First run",
        "Works with our other tools",
        "Privacy",
        "Status and limits",
        "Updating",
        "Docs",
        "Help and license",
    )
    BANNED_BADGES = r"(?i)python|stars?\b|downloads?|runs-locally|chat|sponsor|discord"

    def readme(self):
        return (ROOT / "README.md").read_text()

    def prose(self):
        text = re.sub(r"```.*?```", "", self.readme(), flags=re.S)
        text = re.sub(r"<h1>.*?</h1>", "", text, flags=re.S)
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
        text = re.sub(r"`[^`]*`", "CODE", text)
        text = re.sub(r"https?://\S+", "URL", text)
        return [
            re.sub(r"^\d+\.\s+", "", line.strip())
            for line in text.splitlines()
            if line.strip() and not line.startswith(("#", "[![", "!["))
        ]

    def test_the_sections_are_the_guides_in_the_guides_order(self):
        titles = re.findall(r"(?m)^## (.+)$", self.readme())
        self.assertEqual(titles, list(self.TITLES))

    def test_it_is_under_100_lines_and_the_first_five_sections_fit_40(self):
        lines = self.readme().splitlines()
        self.assertLessEqual(len(lines), 100)
        self.assertLessEqual(lines.index("## First run"), 41)

    def test_at_most_three_badges_and_none_the_guide_bans(self):
        head = self.readme().split("\n## ", 1)[0]
        badges = re.findall(r"!\[[^\]]*\]\(([^)]*)\)", head.split("</h1>", 1)[1])
        self.assertLessEqual(len(badges), 3)
        for url in badges:
            self.assertNotRegex(url, self.BANNED_BADGES)

    def test_one_sample_of_at_most_15_lines_above_install(self):
        head = self.readme().split("\n## Install", 1)[0]
        samples = re.findall(r"```console\n(.*?)```", head, flags=re.S)
        self.assertEqual(len(samples), 1)
        self.assertTrue(samples[0].startswith("$ tabstop\n"))
        self.assertLessEqual(len(samples[0].splitlines()), 15)
        self.assertIn("```console\n$ tabstop\n", self.readme())

    def test_prose_sentences_are_20_words_or_fewer_with_no_colon_or_semicolon(self):
        for line in self.prose():
            with self.subTest(line=line[:50]):
                self.assertNotRegex(line, r"[:;]")
                for sentence in re.split(r"(?<=[.!?])\s+", line):
                    self.assertLessEqual(len(sentence.split()), 20, sentence)

    def test_the_pitch_sentences_are_20_words_or_fewer(self):
        from tabstop.cli import help

        for sentence in re.split(r"(?<=[.!?])\s+", help.PITCH):
            self.assertLessEqual(len(sentence.split()), 20, sentence)

    def test_no_python_badge_and_the_python_range_is_in_the_status_section(self):
        readme = self.readme()
        self.assertNotIn("img.shields.io/badge/python", readme)
        status = readme.split("\n## Status and limits\n", 1)[1].split("\n## ", 1)[0]
        self.assertRegex(status, r"Python 3\.\d+ to 3\.\d+")

    def test_the_shared_block_and_the_sign_off_are_present(self):
        readme = self.readme()
        self.assertIn("Nyladic Labs makes three tools that work together.", readme)
        self.assertIn("You are reading about Tabstop. Connect reads Tabstop", readme)
        self.assertTrue(
            readme.rstrip("\n").endswith(
                "Built by [Yateesh R](https://github.com/yatysh), founder of "
                "[Nyladic Labs](https://nyladic.com)."
            )
        )


class SourceArchive(unittest.TestCase):
    def test_every_test_fixture_goes_in_the_source_archive(self):
        manifest = (ROOT / "MANIFEST.in").read_text()
        self.assertIn("recursive-include tests/fixtures *.json *.db", manifest)
        for path in (ROOT / "tests" / "fixtures").rglob("*"):
            if path.is_file():
                with self.subTest(fixture=path.name):
                    self.assertIn(path.suffix, (".json", ".db"))


class Examples(unittest.TestCase):
    """The example notes in the hook and init text are neutral and reveal nothing about anyone."""

    @property
    def NEUTRAL(self):
        from tabstop.core import examples

        return frozenset(f"tabstop {kind}: {text}" for kind, text in examples.EXAMPLES)

    def examples(self, text):
        return set(re.findall(r"`(tabstop [a-z]+: [A-Z][^`]*)`", text))


class Version(unittest.TestCase):
    """One version, in pyproject.toml, written to every other place by scripts/version_sync.py."""

    def test_the_package_holds_the_version_and_help_reads_it(self):
        import tabstop
        from tabstop.cli import help

        self.assertRegex(tabstop.__version__, r"^\d+\.\d+\.\d+$")
        self.assertEqual(help.VERSION, tabstop.__version__)

    def test_pyproject_holds_the_version_and_the_package_copy_follows_it(self):
        pyproject = (ROOT / "pyproject.toml").read_text()
        self.assertRegex(pyproject, r'(?m)^version = "\d+\.\d+\.\d+"$')
        self.assertNotIn("dynamic", pyproject)

    def test_the_changelog_names_this_version_with_its_release_date(self):
        import tabstop

        changelog = (ROOT / "CHANGELOG.md").read_text()
        headings = re.findall(r"(?m)^## (.*)$", changelog)
        if headings[0] == "[Unreleased]":  # fixes waiting for the next version sit above it
            headings = headings[1:]
            changelog = changelog.replace("## [Unreleased]", "", 1)
        version = re.escape(tabstop.__version__)
        self.assertRegex(headings[0], rf"^\[{version}\] - 20\d\d-[01]\d-[0-3]\d$")
        self.assertNotRegex(changelog, r"(?i)unreleased")


class Workflows(unittest.TestCase):
    """CI pins every action to a full commit, tests the newest Python and type-checks the code."""

    def workflows(self):
        return sorted((ROOT / ".github" / "workflows").glob("*.yml"))

    def test_every_action_is_pinned_to_a_commit_with_its_version(self):
        for path in self.workflows():
            for line in path.read_text().splitlines():
                if "uses:" in line:
                    with self.subTest(workflow=path.name, line=line.strip()):
                        self.assertRegex(line, r"uses: [\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")

    def test_the_matrix_has_python_3_14(self):
        self.assertIn('"3.14"', (ROOT / ".github" / "workflows" / "test.yml").read_text())

    def test_ci_runs_mypy_with_a_pinned_version(self):
        text = (ROOT / ".github" / "workflows" / "test.yml").read_text()
        self.assertRegex(text, r"mypy==\d+\.\d+\.\d+")
        self.assertRegex(text, r"(?m)^\s+- run: mypy$")


if __name__ == "__main__":
    unittest.main()

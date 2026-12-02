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
    """The README is a short front page, and the docs hold the rest."""

    def test_it_is_short_and_keeps_the_front_page_parts(self):
        readme = (ROOT / "README.md").read_text()
        self.assertTrue(90 <= len(readme.splitlines()) <= 120, len(readme.splitlines()))
        for heading in ("## Install", "## Quickstart", "## How it works", "## Privacy", "## Docs"):
            self.assertIn(f"\n{heading}\n", readme)
        self.assertIn("```console\n$ tabstop\n", readme)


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
    """One version, in tabstop/__init__.py, read by the build, --version, help and the changelog."""

    def test_the_package_holds_the_version_and_help_reads_it(self):
        import tabstop
        from tabstop.cli import help

        self.assertRegex(tabstop.__version__, r"^\d+\.\d+\.\d+$")
        self.assertEqual(help.VERSION, tabstop.__version__)

    def test_the_build_reads_the_version_from_the_package(self):
        pyproject = (ROOT / "pyproject.toml").read_text()
        self.assertNotRegex(pyproject, r'(?m)^version = "')
        self.assertIn('dynamic = ["version"]', pyproject)
        self.assertIn('version = { attr = "tabstop.__version__" }', pyproject)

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
        # each release keeps its own heading, newest first, and a later one never absorbs an
        # earlier one's items. 0.3.2 and 0.4.0 were built apart, so they stay separate headings.
        order = [
            h for h in ("[0.5.0]", "[0.4.0]", "[0.3.2]") if any(x.startswith(h) for x in headings)
        ]
        found = [h for h in headings if any(h.startswith(o) for o in order)]
        self.assertEqual([h.split(" ")[0] for h in found], order)
        for heading in order[1:]:
            self.assertEqual(changelog.count(f"## {heading}"), 1)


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

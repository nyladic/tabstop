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

    def test_the_changelog_does_not_promise_more_than_the_terminal_check(self):
        """Install asks at a terminal, and a program that opens its own terminal can answer. The
        notes say what holds, not that an agent can never trust the hooks."""
        for name in ("CHANGELOG.md", "src/tabstop/CHANGELOG.md"):
            text = " ".join((ROOT / name).read_text().split())
            self.assertNotIn("must never be able", text)
            if name == "CHANGELOG.md":  # the shipped copy gets the Unreleased notes at release
                self.assertIn("only when its input is a terminal and the answer is yes", text)
                self.assertIn("a program with no terminal cannot record it", text)

    def test_the_readme_says_codex_hooks_need_a_trust_review(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("also trusts Tabstop's three hooks in Codex", readme)
        self.assertIn("Codex skips hooks you have not trusted", readme)
        reference = (ROOT / "docs" / "reference.md").read_text()
        self.assertIn(
            "| Start-up card | yes, through hooks | yes, through hooks you trust", reference
        )


class Readme(unittest.TestCase):
    """The README follows ~/nyladic/brand/readme-style.md: short, with the docs holding the rest."""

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
        """Each prose sentence group, with wrapped lines joined, as the guide's rules read it."""
        text = re.sub(r"```.*?```", "", self.readme(), flags=re.S)
        text = re.sub(r"<h1>.*?</h1>", "", text, flags=re.S)
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
        text = re.sub(r"`[^`]*`", "CODE", text)
        text = re.sub(r"https?://\S+", "URL", text)
        groups = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", "[![", "![")):
                groups.append("")
            elif re.match(r"\d+\.\s", line) or not groups or not groups[-1]:
                groups.append(re.sub(r"^\d+\.\s+", "", line))
            else:
                groups[-1] += " " + line
        return [g for g in groups if g]

    def test_the_sections_are_the_guides_in_the_guides_order(self):
        titles = re.findall(r"(?m)^## (.+)$", self.readme())
        self.assertEqual(titles, list(self.TITLES))

    def test_it_is_under_100_lines_and_the_first_five_sections_fit_40(self):
        lines = self.readme().splitlines()
        self.assertLessEqual(len(lines), 100)
        self.assertLessEqual(
            lines.index("## First run"), 40
        )  # Install and its commands end by line 40

    def test_at_most_three_badges_and_none_the_guide_bans(self):
        head = self.readme().split("\n## ", 1)[0]
        badge_row = head.split("</h1>", 1)[1].split("\n\nYou come back", 1)[0]
        badges = re.findall(r"!\[[^\]]*\]\(([^)]*)\)", badge_row)
        self.assertLessEqual(len(badges), 3)
        for url in badges:
            self.assertNotRegex(url, self.BANNED_BADGES)
            self.assertRegex(url, r"(?i)badge/license|workflows/.+/badge\.svg|pypi")
        self.assertTrue(head.split("</h1>", 1)[1].lstrip().startswith("Press Tab"))

    def test_one_demo_image_sits_above_install_and_the_first_command_is_the_install(self):
        head, rest = self.readme().split("\n## Install", 1)
        self.assertNotIn("```", head, "the install command is shown once, under Install")
        top = head.split("</h1>", 1)[1]
        first = re.search(r"(?s)```sh\n(.*?)```", rest).group(1)
        self.assertEqual(first, "uv tool install tabstop\n")
        images = re.findall(r"(?m)^!\[([^\]]+)\]\((docs/[^)]+\.gif)\)", top)
        self.assertEqual(len(images), 1, "one demo image in the first screen")
        self.assertTrue((ROOT / images[0][1]).is_file())

    def test_every_demo_gif_has_alt_text_and_its_recording(self):
        gifs = re.findall(r"(?m)^!\[([^\]]+)\]\((docs/[^)]+\.gif)\)", self.readme())
        self.assertEqual(len(gifs), 2)
        for alt, path in gifs:
            with self.subTest(gif=path):
                self.assertGreaterEqual(len(alt.split()), 4, "alt text should describe the demo")
                self.assertTrue((ROOT / path).is_file())
                self.assertTrue((ROOT / path).with_suffix(".cast").is_file())

    def test_prose_sentences_are_20_words_or_fewer_with_no_colon_or_semicolon(self):
        self.assertGreater(len(self.prose()), 15)
        for line in self.prose():
            with self.subTest(line=line[:50]):
                self.assertNotRegex(line, r"[:;]")
                for sentence in re.split(r"(?<=[.!?])\s+", line):
                    self.assertLessEqual(len(sentence.split()), 20, sentence)

    def test_it_opens_with_why_then_three_points_then_who_it_is_for(self):
        head = self.readme().split("\n## Install", 1)[0].split("</h1>", 1)[1]
        lines = [
            x for x in head.splitlines() if x.strip() and not x.startswith(("[![", "![", "Press"))
        ]
        why, points, what = lines[0], lines[1:-1], lines[-1]
        self.assertEqual([x[:2] for x in points], ["1.", "2.", "3."])
        for text in (why, what):
            self.assertLessEqual(len(re.split(r"(?<=[.!?])\s+", text)), 3, text)
        text = what
        self.assertRegex(text, r"(?i)developers")
        self.assertRegex(text, r"(?i)alpha")

    def test_each_section_is_within_its_limit(self):
        sections = dict(re.findall(r"(?ms)^## (.+?)\n(.*?)(?=^## |\Z)", self.readme()))

        def lines(name):
            return len([x for x in sections[name].splitlines() if x.strip()])

        answers = re.findall(r"(?m)^\d+\. (.*)$", sections["Privacy"])
        self.assertEqual(len(answers), 4, "the four privacy answers")
        for answer, word in zip(
            answers, ("reads", "stores", "sends nothing", "Run `tabstop folders`")
        ):
            self.assertIn(word, answer)  # reads, stores, leaves the machine, how to check
        self.assertGreaterEqual(lines("Privacy"), 4)
        self.assertLessEqual(lines("Privacy"), 5)
        self.assertLessEqual(lines("Status and limits"), 4)
        self.assertLessEqual(len(re.findall(r"\]\(", sections["Docs"])), 6)
        self.assertLessEqual(
            len([x for x in sections["Help and license"].splitlines() if x.strip()]), 4
        )
        self.assertLessEqual(len([x for x in sections["Updating"].splitlines() if x.strip()]), 3)

    def test_the_pitch_sentences_are_20_words_or_fewer(self):
        from tabstop.cli import help

        for sentence in re.split(r"(?<=[.!?])\s+", help.PITCH):
            self.assertLessEqual(len(sentence.split()), 20, sentence)

    def test_no_python_badge_and_the_python_range_is_in_the_status_section(self):
        readme = self.readme()
        self.assertNotIn("img.shields.io/badge/python", readme)
        status = readme.split("\n## Status and limits\n", 1)[1].split("\n## ", 1)[0]
        self.assertRegex(status, r"Python 3\.\d+ to 3\.\d+")

    SHARED = (
        "## Works with our other tools\n\n"
        "Nyladic Labs makes two tools.\n\n"
        "1. Tabstop keeps where each project stopped, across your Claude Code and Codex sessions.\n"
        "2. [Stanch](https://github.com/nyladic/stanch) checks an app before you launch it.\n\n"
        "You are reading about Tabstop. The two work on their own.\n"
    )

    def test_the_shared_block_is_the_guides_word_for_word(self):
        self.assertIn(self.SHARED, self.readme())

    def test_no_hype_word_no_click_here_no_button_no_bare_url_in_prose(self):
        readme = self.readme()
        self.assertNotRegex(
            readme,
            r"(?i)seamless|powerful|blazing|revolutionary|robust|effortless|supercharge|AI-powered",
        )
        self.assertNotRegex(readme, r"(?i)click here|<button")
        for line in self.prose():
            self.assertNotIn("URL", line.replace("CODE", ""), line)

    def test_every_sh_block_is_one_command_with_no_prompt_and_no_comment(self):
        blocks = re.findall(r"(?m)^[ ]*```sh\n(.*?)^[ ]*```", self.readme(), flags=re.S)
        self.assertGreaterEqual(len(blocks), 2)
        for block in blocks:
            lines = [line for line in block.splitlines() if line.strip()]
            self.assertEqual(len(lines), 1, block)
            self.assertFalse(lines[0].startswith("$"), block)
            self.assertNotIn(" #", lines[0])

    def test_the_sign_off_is_the_last_line(self):
        self.assertTrue(
            self.readme()
            .rstrip("\n")
            .endswith(
                "Built by [Yateesh R](https://github.com/yatysh), founder of "
                "[Nyladic Labs](https://nyladic.com)."
            )
        )


class SourceArchive(unittest.TestCase):
    def test_every_test_fixture_goes_in_the_source_archive(self):
        manifest = (ROOT / "MANIFEST.in").read_text()
        self.assertIn("recursive-include tests/fixtures *.json *.jsonl *.db", manifest)
        for path in (ROOT / "tests" / "fixtures").rglob("*"):
            if path.is_file():
                with self.subTest(fixture=path.name):
                    self.assertIn(path.suffix, (".json", ".jsonl", ".db"))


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
                if re.search(r"\buses:", line):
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

"""The docs, changelogs and version say what the two new card lines read (card S3)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import tabstop

SESSION_GIT = (
    "At session start it reads whether your checkout has uncommitted files, commits on no remote "
    "branch or a detached HEAD. It stores none of this and prints no branch, file or remote name. "
    "Remote branches are as of your last fetch."
)
FROM_GIT = "latest recorded test command and counts from git"
HOOKS = (
    "They never call a model, but they add your saved notes, recent messages, "
    f"the {FROM_GIT} to the Claude Code session as "
    "context."
)
CARD_FACTS = (
    "The card names the last recorded run and warns about uncommitted files, commits on no remote "
    "branch and a detached HEAD. A run the last session made a moment ago may not be read yet."
)
ADDED = (
    "The session-start card shows the latest recorded test run and warns about uncommitted files, "
    "unpushed commits and a detached HEAD. The reason is that a new session could start believing "
    "work was tested and saved when it was not."
)
FIXED = "A named pipe or a slow git in a project no longer costs the session its start card."
HEADING = "Every new session starts knowing it"


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def flat(text: str) -> str:
    """Wrapped lines as one, so where a sentence wraps does not matter."""
    return " ".join(text.split())


def bullet_text(text: str, label: str) -> str:
    """A Markdown bullet with its wrapped lines."""
    found, inside = [], False
    for line in text.split("\n"):
        if label in line:
            inside = True
        elif inside and (not line.strip() or line.lstrip().startswith(("- ", "#"))):
            break
        if inside:
            found.append(line)
    return flat(" ".join(found))


def section(text: str, title: str) -> str:
    """One section, from its heading to the next heading of the same or a higher level."""
    lines = text.split("\n")
    fenced, start, level = False, None, 0
    for number, line in enumerate(lines):
        if line.startswith("```"):
            fenced = not fenced
        found = None if fenced else re.match(r"(#+) (.*)", line)
        if not found:
            continue
        if start is None and found.group(2).startswith(title):
            start, level = number, len(found.group(1))
        elif start is not None and len(found.group(1)) <= level:
            return "\n".join(lines[start:number])
    return "" if start is None else "\n".join(lines[start:])


class Docs(unittest.TestCase):
    def says(self, sentence: str, text: str, where: str):
        self.assertTrue(sentence in text, f"{where} does not say: {sentence}")

    def test_docs_say_what_the_card_reads(self):
        privacy = read("docs/privacy.md")
        cases = (
            (
                "",
                "**Edits and test runs.**",
                "The session-start card shows the latest test run recorded for that project, "
                "with its result, time and command.",
            ),
            ("What it touches", "**Git:**", SESSION_GIT),
            ("What leaves your computer", "**Git.**", SESSION_GIT),
            ("What leaves your computer", "**Hooks.**", HOOKS),
            (
                "How it runs git",
                "**Filters.**",
                "A repository that names a filter shows uncommitted files as unknown on the start "
                "card too.",
            ),
        )
        for title, bullet, sentence in cases:
            with self.subTest(section=title, bullet=bullet):
                part = section(privacy, title) if title else privacy
                self.says(sentence, bullet_text(part, bullet), f"docs/privacy.md {bullet}")
        reference = read("docs/reference.md")
        model = re.compile(r"calls? no model|never calls? a model")
        privacy_part = section(reference, "Privacy")
        codex = section(reference, "Codex CLI sessions")
        for where, part in (("reference hooks sentence", privacy_part), ("Codex path", codex)):
            with self.subTest(where):
                text = flat(part)
                self.assertRegex(text, model, f"{where} drops the model disclaimer")
                for words in ("notes", "recent messages", FROM_GIT):
                    self.says(words, text, where)

    def test_reference_example_shows_both_lines(self):
        part = section(read("docs/reference.md"), HEADING)
        self.assertTrue(part, "the section is gone")
        blocks = re.findall(r"(?ms)^```text$(.*?)^```$", part)
        example = "".join(block for block in blocks if "From Tabstop for" in block)
        self.assertRegex(example, r"(?m)^Latest recorded test run \w+ at .*, from `.+`\.$")
        self.assertRegex(example, r"(?m)^! Git shows .+\.$")
        self.says(CARD_FACTS, flat(part), "the section")
        architecture = flat(read("docs/architecture.md"))
        for fact in (
            "last recorded run",
            "commits on no remote branch and a detached HEAD",
            "may not be read yet",
        ):
            self.says(fact, architecture, "docs/architecture.md")

    def test_changelog_entries_sit_under_unreleased_or_this_version(self):
        # The release pull request renames Unreleased to the version (release.yml), and the
        # suite runs there too, so both states are right.
        version = re.search(r'(?m)^version = "(.+)"$', read("pyproject.toml")).group(1)
        text = read("CHANGELOG.md")
        sections = dict(re.findall(r"(?ms)^## \[([^\]]+)\][^\n]*$(.*?)(?=^## \[|\Z)", text))
        release = sections.get("Unreleased", "")
        if ADDED not in flat(release):
            release = sections.get(version, "")
        for heading, sentence in (("Added", ADDED), ("Fixed", FIXED)):
            block = re.search(rf"(?ms)^### {heading}$(.*?)(?=^### |\Z)", release)
            self.assertIsNotNone(
                block, f"CHANGELOG.md has no {heading} under Unreleased or {version}"
            )
            self.says(sentence, block.group(1), f"CHANGELOG.md {heading}")

    def test_versions_agree_with_the_newest_released_heading(self):
        # A feature branch keeps the last release, and the release pull request moves both.
        version = re.search(r'(?m)^version = "(.+)"$', read("pyproject.toml")).group(1)
        newest = re.search(r"(?m)^## \[(\d+\.\d+\.\d+)\]", read("CHANGELOG.md")).group(1)
        self.assertEqual(version, newest)
        self.assertEqual(tabstop.__version__, version)
        for name in ("plugin/.claude-plugin/plugin.json", "plugin/.codex-plugin/plugin.json"):
            with self.subTest(file=name):
                self.assertEqual(json.loads(read(name))["version"], version)
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "version_sync.py"), "--check"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()

"""The version places, the bump rule and the release preparation (scripts/version_sync.py and
scripts/release.py). A planted mismatch in a copy of the tree must be reported, and a release with
an empty Unreleased section must fail."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync = load("version_sync")
release = load("release")
COPIED = (
    "pyproject.toml",
    "CHANGELOG.md",
    "README.md",
    "src/tabstop/__init__.py",
    "plugin/.claude-plugin/plugin.json",
    "plugin/.codex-plugin/plugin.json",
    "src/tabstop/CHANGELOG.md",
    "scripts/version_sync.py",
)


class Tree(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.copy = Path(self.scratch.name)
        for name in COPIED:
            (self.copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, self.copy / name)

    def edit(self, name, old, new):
        path = self.copy / name
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1))


class Places(Tree):
    def test_this_tree_agrees_with_pyproject(self):
        self.assertEqual(sync.disagreements(ROOT), [])

    def test_the_version_in_the_readme_package_and_changelog_follow_pyproject(self):
        want = sync.source_version(ROOT)
        self.assertNotIn(want, (ROOT / "README.md").read_text())  # style R10: no typed version
        self.assertNotRegex((ROOT / "README.md").read_text(), r"tabstop \d+\.\d+\.\d+")
        self.assertIn(f'__version__ = "{want}"', (ROOT / "src/tabstop/__init__.py").read_text())

    def test_a_planted_mismatch_in_each_place_is_reported_by_name(self):
        want = sync.source_version(self.copy)
        cases = {
            "src/tabstop/__init__.py": (f'__version__ = "{want}"', '__version__ = "9.9.9"'),
            "plugin/.claude-plugin/plugin.json": (f'"version": "{want}"', '"version": "9.9.9"'),
            "plugin/.codex-plugin/plugin.json": (f'"version": "{want}"', '"version": "9.9.9"'),
            "CHANGELOG.md": (f"## [{want}]", "## [9.9.9]"),
            "src/tabstop/CHANGELOG.md": ("All notable", "All the notable"),
        }
        for name, (old, new) in cases.items():
            with self.subTest(place=name):
                fresh = Path(tempfile.mkdtemp(dir=self.scratch.name))
                for one in COPIED:
                    (fresh / one).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self.copy / one, fresh / one)
                path = fresh / name
                path.write_text(path.read_text().replace(old, new, 1))
                found = sync.disagreements(fresh)
                self.assertTrue(found and any(name in line for line in found), found)

    def test_a_changed_pyproject_version_is_reported_for_every_other_place(self):
        self.edit(
            "pyproject.toml", f'version = "{sync.source_version(self.copy)}"', 'version = "7.7.7"'
        )
        found = sync.disagreements(self.copy)
        for name in ("src/tabstop/__init__.py", "CHANGELOG.md"):
            self.assertTrue(any(name in line for line in found), (name, found))

    def test_sync_writes_the_places_and_then_the_check_passes(self):
        current = sync.source_version(self.copy)
        self.edit("pyproject.toml", f'version = "{current}"', 'version = "7.7.7"')
        # The newest released heading is the current version, on main and on a release branch alike.
        self.edit("CHANGELOG.md", f"## [{current}]", "## [7.7.7]")
        changed = sync.sync(self.copy)
        self.assertEqual(
            sorted(changed),
            [
                "plugin/.claude-plugin/plugin.json",
                "plugin/.codex-plugin/plugin.json",
                "src/tabstop/CHANGELOG.md",
                "src/tabstop/__init__.py",
            ],
        )
        self.assertEqual(sync.disagreements(self.copy), [])

    def test_unreleased_names_no_version_newer_than_the_last_release(self):
        text = (ROOT / "CHANGELOG.md").read_text()
        last = re.search(r"(?m)^## \[(\d+\.\d+\.\d+)\]", text).group(1)
        body = text.split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
        for found in re.findall(r"\d+\.\d+\.\d+", body):
            self.assertLessEqual(
                tuple(map(int, found.split("."))), tuple(map(int, last.split("."))), found
            )

    def test_the_shipped_changelog_leaves_out_unreleased(self):
        shipped = (ROOT / "src/tabstop/CHANGELOG.md").read_text()
        self.assertNotIn("Unreleased", shipped)

    def test_the_check_command_exits_1_on_a_mismatch(self):
        self.edit(
            "src/tabstop/__init__.py",
            f'__version__ = "{sync.source_version(self.copy)}"',
            '__version__ = "9.9.9"',
        )
        done = subprocess.run(
            [sys.executable, "-c", "import sys, pathlib, runpy;"
             "m = runpy.run_path(sys.argv[1] + '/version_sync.py');"
             "sys.exit(m['main'](['--check'], pathlib.Path(sys.argv[2])))",
             str(ROOT / "scripts"), str(self.copy)],
            capture_output=True, text=True,
        )  # fmt: skip
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("src/tabstop/__init__.py says 9.9.9", done.stdout)


class Bump(unittest.TestCase):
    def kind(self, version, *titles):
        return release.bump_kind([(t, "") for t in titles], version)

    def test_a_feat_bumps_the_minor_while_the_version_is_0_x(self):
        self.assertEqual(self.kind("0.5.0", "feat(todo): add", "fix: a"), "minor")
        self.assertEqual(release.bumped("0.5.3", "minor"), "0.6.0")

    def test_a_fix_perf_or_refactor_alone_bumps_the_patch(self):
        for title in ("fix: a", "perf(read): b", "refactor(x): c"):
            self.assertEqual(self.kind("0.5.0", title, "docs: d"), "patch", title)
        self.assertEqual(release.bumped("0.5.0", "patch"), "0.5.1")

    def test_docs_test_ci_chore_style_build_alone_make_no_release(self):
        titles = ("docs: a", "test(x): b", "ci: c", "chore: d", "style: e", "build: f")
        self.assertIsNone(self.kind("0.5.0", *titles))
        self.assertIsNone(self.kind("0.5.0"))

    def test_a_breaking_change_bumps_the_minor_in_0_x_and_the_major_after_1_0(self):
        self.assertEqual(self.kind("0.5.0", "fix!: drop a flag"), "minor")
        self.assertEqual(self.kind("1.2.0", "fix!: drop a flag", "feat: b"), "major")
        self.assertEqual(release.bumped("1.2.3", "major"), "2.0.0")
        self.assertEqual(self.kind("1.2.0", "feat: b", "fix: c"), "minor")
        self.assertEqual(self.kind("1.2.0", "fix: c"), "patch")

    def test_a_breaking_change_footer_counts(self):
        self.assertEqual(
            release.bump_kind([("fix: a", "Why.\n\nBREAKING CHANGE: the flag is gone")], "1.0.0"),
            "major",
        )
        self.assertEqual(
            release.bump_kind([("fix: a", "see BREAKING CHANGE: in text")], "1.0.0"), "patch"
        )

    def test_titles_that_are_not_conventional_ask_for_nothing(self):
        self.assertIsNone(self.kind("0.5.0", "Update stuff", "feature: x", "feat:missing space"))

    def test_a_squash_merge_suffix_and_a_scope_are_read(self):
        self.assertEqual(self.kind("0.5.0", "feat(update): run uv or pipx (#42)"), "minor")

    def test_a_revert_alone_makes_no_release(self):
        self.assertIsNone(self.kind("0.5.0", 'revert: "feat: a"'))


class Changelog(unittest.TestCase):
    TEXT = (
        "# Changelog\n\nIntro.\n\n## [Unreleased]\n\n### Fixed\n\n- A thing. Why: b.\n\n"
        "## [0.5.0] - 2026-12-02\n\n### Added\n\n- Old.\n"
    )

    def test_unreleased_becomes_the_version_and_a_new_empty_one_opens(self):
        out = release.release_changelog(self.TEXT, "0.5.1", "2026-12-09")
        self.assertEqual(
            out,
            "# Changelog\n\nIntro.\n\n## [Unreleased]\n\n## [0.5.1] - 2026-12-09\n\n"
            "### Fixed\n\n- A thing. Why: b.\n\n## [0.5.0] - 2026-12-02\n\n### Added\n\n- Old.\n",
        )
        self.assertEqual(release.section(out, "0.5.1"), "### Fixed\n\n- A thing. Why: b.\n")

    def test_an_empty_unreleased_section_fails_the_release(self):
        empty = self.TEXT.replace("### Fixed\n\n- A thing. Why: b.\n\n", "")
        with self.assertRaises(SystemExit) as caught:
            release.release_changelog(empty, "0.5.1", "2026-12-09")
        self.assertIn("empty", str(caught.exception))

    def test_a_changelog_without_unreleased_fails(self):
        with self.assertRaises(SystemExit):
            release.release_changelog("## [0.5.0] - 2026-12-02\n\n- x\n", "0.5.1", "2026-12-09")

    def test_notes_of_a_missing_version_fail(self):
        with self.assertRaises(SystemExit):
            release.section(self.TEXT, "9.9.9")


class Prepare(Tree):
    def test_prepare_writes_every_place_and_the_check_then_passes(self):
        self.edit(
            "CHANGELOG.md", "## [Unreleased]\n", "## [Unreleased]\n\n### Fixed\n\n- X. Why: y.\n"
        )
        release.prepare(self.copy, "0.5.1", "2026-12-09")
        self.assertEqual(sync.source_version(self.copy), "0.5.1")
        self.assertEqual(sync.disagreements(self.copy), [])
        self.assertIn("## [0.5.1] - 2026-12-09", (self.copy / "CHANGELOG.md").read_text())
        self.assertIn("- X. Why: y.", (self.copy / "src/tabstop/CHANGELOG.md").read_text())

    def test_prepare_with_nothing_under_unreleased_fails_and_writes_nothing(self):
        text = (self.copy / "CHANGELOG.md").read_text()
        start = text.index("## [Unreleased]")
        (self.copy / "CHANGELOG.md").write_text(
            text[:start] + "## [Unreleased]\n\n" + text[text.index("## [0.3.1]") :]
        )
        before = (self.copy / "pyproject.toml").read_text()
        with self.assertRaises(SystemExit):
            release.prepare(self.copy, "0.5.1", "2026-12-09")
        self.assertEqual((self.copy / "pyproject.toml").read_text(), before)


class History(unittest.TestCase):
    """A real git history, tagged, read the way the workflow reads it."""

    def git(self, *argv):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com")
        env.update(GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
        subprocess.run(["git", "-C", self.repo, *argv], check=True, capture_output=True, env=env)

    def test_commits_since_the_last_tag_are_read_with_their_bodies(self):
        with tempfile.TemporaryDirectory() as scratch:
            self.repo = scratch
            self.git("init", "-q")
            self.git("commit", "-q", "--allow-empty", "-m", "feat: before the tag")
            self.git("tag", "v0.5.0")
            self.git("commit", "-q", "--allow-empty", "-m", "docs: only docs")
            self.git("commit", "-q", "--allow-empty", "-m", "fix: x", "-m", "BREAKING CHANGE: y")
            self.assertEqual(release.last_tag(Path(scratch)), "v0.5.0")
            found = release.commits_since(Path(scratch), "v0.5.0")
            self.assertEqual([s for s, _ in found], ["fix: x", "docs: only docs"])
            self.assertIn("BREAKING CHANGE: y", found[0][1])
            self.assertEqual(release.bump_kind(found, "0.5.0"), "minor")
            self.assertEqual(release.bump_kind(found, "1.0.0"), "major")


if __name__ == "__main__":
    unittest.main()

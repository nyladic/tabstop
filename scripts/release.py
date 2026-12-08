"""Compute the next version from commit titles and prepare a release (standard library only).

    release.py next [--since TAG]           print the next version, or nothing when none is due
    release.py prepare [--since TAG] [--date YYYY-MM-DD] [--dry-run]
    release.py notes VERSION                print that version's CHANGELOG section

The bump follows the release rules. While the version is 0.x, a `feat` or a breaking change bumps
the minor, otherwise a `fix`, `perf` or `refactor` bumps the patch. From 1.0 a breaking change
bumps the major. `docs`, `test`, `ci`, `chore`, `style`, `build` and `revert` alone make no
release. `prepare` renames `## [Unreleased]` in CHANGELOG.md to the version and date, opens a new
empty Unreleased section, writes the version into pyproject.toml, and runs version_sync.py.
CHANGELOG.md stays hand-written, and an empty Unreleased section fails the release.
"""

import argparse
import difflib
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TITLE = re.compile(r"^(?P<type>[a-z]+)(?:\([^)]*\))?(?P<bang>!)?: \S")
BREAKING = re.compile(r"(?m)^BREAKING[ -]CHANGE: ")
PATCH_TYPES = {"fix", "perf", "refactor"}
RANK = {"patch": 1, "minor": 2, "major": 3}
FILES = (
    "pyproject.toml",
    "CHANGELOG.md",
    "src/tabstop/__init__.py",
    "plugin/.claude-plugin/plugin.json",
    "plugin/.codex-plugin/plugin.json",
)
EMPTY_UNRELEASED = "## [Unreleased]\n\n"


def classify(subject: str, body: str = "") -> str | None:
    """What one commit asks for, as patch, minor, major or None. A title that is not a
    Conventional Commit asks for nothing."""
    found = TITLE.match(subject.strip())
    if not found:
        return None
    breaking = bool(found["bang"]) or bool(BREAKING.search(body))
    if breaking:
        return "major"
    if found["type"] == "feat":
        return "minor"
    return "patch" if found["type"] in PATCH_TYPES else None


def bump_kind(commits: list[tuple[str, str]], version: str) -> str | None:
    """The bump (patch, minor or major) these (subject, body) commits call for at `version`."""
    asked = [kind for subject, body in commits if (kind := classify(subject, body))]
    if not asked:
        return None
    kind = max(asked, key=RANK.__getitem__)
    if kind == "major" and version.startswith("0."):
        return "minor"  # a 0.x version never reaches 1.0 by itself
    return kind


def bumped(version: str, kind: str) -> str:
    major, minor, patch = (int(part) for part in version.split("."))
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def release_changelog(text: str, version: str, day: str) -> str:
    """The changelog with Unreleased renamed to the version and date and a new empty Unreleased
    above it. An Unreleased section with no content fails."""
    found = re.search(r"(?ms)^## \[Unreleased\][ \t]*\n(.*?)(?=^## \[\d|\Z)", text)
    if not found:
        raise SystemExit("CHANGELOG.md has no ## [Unreleased] section")
    if not found.group(1).strip():
        raise SystemExit("The Unreleased section of CHANGELOG.md is empty, so there is no release")
    body_at = found.start(1)
    return text[: found.start()] + EMPTY_UNRELEASED + f"## [{version}] - {day}\n" + text[body_at:]


def section(text: str, version: str) -> str:
    """One released version's section body, or an error when it is missing or empty."""
    found = re.search(rf"(?ms)^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text)
    if not found or not found.group(1).strip():
        raise SystemExit(f"CHANGELOG.md has no content for {version}")
    return found.group(1).strip() + "\n"


def git(root: Path, *argv: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *argv], capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise SystemExit(f"git {' '.join(argv)} failed. {done.stderr.strip()}")
    return done.stdout


def last_tag(root: Path) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def commits_since(root: Path, tag: str) -> list[tuple[str, str]]:
    """(subject, body) of each commit after `tag`, or of all history when there is no tag."""
    span = f"{tag}..HEAD" if tag else "HEAD"
    raw = git(root, "log", span, "--format=%s%x1f%b%x1e")
    pairs = (chunk.strip("\n").split("\x1f", 1) for chunk in raw.split("\x1e") if chunk.strip())
    return [(one[0], one[1] if len(one) > 1 else "") for one in pairs]


def sync_module(root: Path):
    spec = importlib.util.spec_from_file_location("version_sync", root / "scripts/version_sync.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(root: Path, version: str, day: str) -> None:
    """Write the release into the files under `root`."""
    changelog = root / "CHANGELOG.md"
    changelog.write_text(release_changelog(changelog.read_text(), version, day))
    pyproject = root / "pyproject.toml"
    text = pyproject.read_text()
    new, count = re.subn(
        r'(?m)^(version = ")\d+\.\d+\.\d+(")', rf"\g<1>{version}\g<2>", text, count=1
    )
    if count != 1:
        raise SystemExit("pyproject.toml holds no version line")
    pyproject.write_text(new)
    sync_module(root).sync(root)


def plan(root: Path, since: str | None) -> tuple[str, str, str, int] | None:
    """(current, next, tag used, commit count), or None when no release is due."""
    tag = last_tag(root) if since is None else since
    commits = commits_since(root, tag)
    current = sync_module(root).source_version(root)
    kind = bump_kind(commits, current)
    return (current, bumped(current, kind), tag, len(commits)) if kind else None


def dry_run(root: Path, since: str | None, day: str) -> int:
    found = plan(root, since)
    if not found:
        print("No release is due. The commits since the last tag make no version bump.")
        return 0
    current, new, tag, count = found
    print(f"Release PR title  chore(release): v{new}")
    print(f"Version           {current} to {new}, from {count} commits since {tag or 'the start'}")
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch)
        for name in (*FILES, "scripts/version_sync.py", "src/tabstop/CHANGELOG.md"):
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / name, copy / name)
        prepare(copy, new, day)
        print("Files changed")
        for name in (*FILES, "src/tabstop/CHANGELOG.md"):
            if (copy / name).read_text() != (root / name).read_text():
                print(f"  {name}")
        print("\nRelease notes (the GitHub release body)\n")
        print(section((copy / "CHANGELOG.md").read_text(), new))
        before = (root / "CHANGELOG.md").read_text().splitlines()
        after = (copy / "CHANGELOG.md").read_text().splitlines()
        print("CHANGELOG.md heading change\n")
        for line in difflib.unified_diff(before, after, "before", "after", n=1, lineterm=""):
            if line.startswith(("+", "-", "@")) and len(line) < 100:
                print(line)
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="release.py")
    parser.add_argument("action", choices=("next", "prepare", "notes"))
    parser.add_argument("version", nargs="?")
    parser.add_argument("--since", help="the tag or commit to count from, default the last tag")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args(argv)
    if options.action == "notes":
        if not options.version:
            parser.error("notes needs a version")
        print(section((ROOT / "CHANGELOG.md").read_text(), options.version), end="")
        return 0
    if options.action == "prepare" and options.dry_run:
        return dry_run(ROOT, options.since, options.date)
    found = plan(ROOT, options.since)
    if options.action == "next":
        print(found[1] if found else "")
        return 0
    if not found:
        print("No release is due.")
        return 0
    prepare(ROOT, found[1], options.date)
    print(found[1])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

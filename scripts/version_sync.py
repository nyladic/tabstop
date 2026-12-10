"""Write the version from pyproject.toml into every other place that names it, or check them.

pyproject.toml holds the one version. This script (standard library only) rewrites the others,
and `--check` lists any place that disagrees without writing. Releases run it, and a test runs
the check so a stale version cannot merge.

    python3 scripts/version_sync.py           write every place
    python3 scripts/version_sync.py --check   list disagreements, exit 1 if any
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = r"\d+\.\d+\.\d+"
SOURCE = ("pyproject.toml", re.compile(rf'(?m)^(version = ")({VERSION})(")'))
# (file, pattern with the version as group 2). Each must match exactly once.
PLACES = (
    ("src/tabstop/__init__.py", re.compile(rf'(?m)^(__version__ = ")({VERSION})(")')),
    ("plugin/.claude-plugin/plugin.json", re.compile(rf'(?m)^(  "version": ")({VERSION})(")')),
    ("plugin/.codex-plugin/plugin.json", re.compile(rf'(?m)^(  "version": ")({VERSION})(")')),
)
HEADING = re.compile(rf"(?m)^## \[({VERSION})\]")
SHIPPED = "src/tabstop/CHANGELOG.md"  # the released sections, which `tabstop update` reads
UNRELEASED = re.compile(r"(?ms)^## \[Unreleased\][^\n]*\n.*?(?=^## \[\d)")


def released(text: str) -> str:
    """The changelog without its Unreleased section."""
    return UNRELEASED.sub("", text, count=1)


def source_version(root: Path = ROOT) -> str:
    """The version pyproject.toml holds."""
    found = SOURCE[1].findall((root / SOURCE[0]).read_text())
    if len(found) != 1:
        raise SystemExit(f"{SOURCE[0]} must hold exactly one version line, found {len(found)}")
    return found[0][1]


def disagreements(root: Path = ROOT) -> list[str]:
    """One sentence for each place whose version is not pyproject.toml's."""
    want = source_version(root)
    problems = []
    for name, pattern in PLACES:
        found = pattern.findall((root / name).read_text())
        if len(found) != 1:
            problems.append(f"{name} must name the version exactly once, and names it {len(found)}")
        elif found[0][1] != want:
            problems.append(f"{name} says {found[0][1]} but pyproject.toml says {want}")
    heading = HEADING.search((root / "CHANGELOG.md").read_text())
    if not heading:
        problems.append("CHANGELOG.md has no version heading")
    elif heading.group(1) != want:
        problems.append(f"CHANGELOG.md's newest heading is {heading.group(1)}, not {want}")
    shipped = root / SHIPPED
    wanted = released((root / "CHANGELOG.md").read_text())
    if not shipped.exists() or shipped.read_text() != wanted:
        problems.append(f"{SHIPPED} is not CHANGELOG.md without its Unreleased section")
    return problems


def sync(root: Path = ROOT) -> list[str]:
    """Rewrite each place to the source version, and return the files that changed."""
    want = source_version(root)
    changed = []
    for name, pattern in PLACES:
        path = root / name
        old = path.read_text()
        new, count = pattern.subn(rf"\g<1>{want}\g<3>", old)
        if count != 1:
            raise SystemExit(f"{name} must name the version exactly once, and names it {count}")
        if new != old:
            path.write_text(new)
            changed.append(name)
    wanted = released((root / "CHANGELOG.md").read_text())
    shipped = root / SHIPPED
    if not shipped.exists() or shipped.read_text() != wanted:
        shipped.write_text(wanted)
        changed.append(SHIPPED)
    return changed


def main(arguments: list[str], root: Path | None = None) -> int:
    root = root or ROOT
    if arguments == ["--check"]:
        problems = disagreements(root)
        for line in problems:
            print(line)
        return 1 if problems else 0
    if arguments:
        print("usage: version_sync.py [--check]")
        return 2
    for name in sync(root):
        print(f"wrote {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

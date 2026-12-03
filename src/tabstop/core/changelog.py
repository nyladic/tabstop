"""Read the released sections of CHANGELOG.md, which ships inside the package as CHANGELOG.md."""

import re
from pathlib import Path

HEADING = re.compile(r"(?m)^## \[(\d+)\.(\d+)\.(\d+)\](?: - (\S+))?[ \t]*$")
Version = tuple[int, int, int]


def parse(text: str) -> str | None:
    """The version in a version string such as 0.5.0, or None when it is not one."""
    return text if re.fullmatch(r"\d+\.\d+\.\d+", text) else None


def key(version: str) -> Version:
    major, minor, patch = (int(part) for part in version.split("."))
    return major, minor, patch


def sections(text: str) -> list[tuple[str, str, str]]:
    """Every released section as (version, date, body), in file order, newest first."""
    found = list(HEADING.finditer(text))
    out = []
    for at, one in enumerate(found):
        end = found[at + 1].start() if at + 1 < len(found) else len(text)
        stop = re.search(r"(?m)^## ", text[one.end() : end])
        body_end = one.end() + stop.start() if stop else end
        version = ".".join(one.group(n) for n in (1, 2, 3))
        out.append((version, one.group(4) or "", text[one.end() : body_end].strip("\n")))
    return out


def between(text: str, old: str, new: str) -> list[tuple[str, str, str]]:
    """The released sections after version `old`, up to and including version `new`."""
    return [s for s in sections(text) if key(old) < key(s[0]) <= key(new)]


def bundled() -> str:
    """The changelog that ships with this copy of Tabstop, or "" when it is missing."""
    path = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""

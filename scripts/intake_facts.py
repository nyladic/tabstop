"""Facts about a pull request, computed from its diff text alone (standard library only).

The diff is read as data. Nothing in it is run, imported or checked out. Two callers share this
module: the `intake-facts` workflow (a read-only check on the pull request) and `intake_review.py`
(the gated review, which recomputes the facts itself and never trusts a file the pull request
could have written).

    python3 scripts/intake_facts.py DIFF_FILE [--json OUT]   print the facts, exit 1 on a hard fail
"""

import json
import re
import sys
import unicodedata
from pathlib import Path

BUCKETS = ("S", "M", "L", "XL")
VERDICTS = ("ok", "needs-human", "blocked")
MAX_BYTES_PER_FILE = 1_000_000

# Characters that reorder text on screen (Trojan Source). Any of them fails the check.
BIDI = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))

SENSITIVE = (
    re.compile(r"^\.github/"),
    re.compile(r"^scripts/"),
    re.compile(r"^(CODEOWNERS|SECURITY\.md|LICENSE|pyproject\.toml|setup\.(py|cfg)|MANIFEST\.in)$"),
    re.compile(r"^(go\.mod|go\.sum|Makefile|\.gitleaks\.toml)$"),
    re.compile(
        r"(^|/)(requirements[^/]*\.txt|package(-lock)?\.json|poetry\.lock|uv\.lock|Pipfile(\.lock)?)$"
    ),
    re.compile(r"(^|/)(Dockerfile|\.gitattributes|\.gitmodules)$"),
)
SOURCE = re.compile(r"(^src/.+\.py$)|(\.go$)")
TEST = re.compile(r"(^tests?/)|(_test\.go$)|(/test_[^/]*\.py$)|(^test_[^/]*\.py$)")

_HEADER = re.compile(r"^diff --git a/(.+?) b/(.+)$")


def bucket(lines: int) -> str:
    """The size class of a change: S under 50 lines, M under 300, L under 1000, XL above."""
    if lines < 50:
        return "S"
    if lines < 300:
        return "M"
    return "L" if lines < 1000 else "XL"


def parse(diff: str) -> list[dict]:
    """Split a unified diff into one record per file. Added lines are kept for the scans."""
    files: list[dict] = []
    cur: dict | None = None
    in_hunk = False
    for raw in diff.split("\n"):
        header = _HEADER.match(raw)
        if header:
            cur = {
                "path": header.group(2),
                "added": 0,
                "removed": 0,
                "added_bytes": 0,
                "binary": False,
                "symlink": False,
                "executable": False,
                "lines": [],
            }
            files.append(cur)
            in_hunk = False
        elif cur is None:
            continue
        elif raw.startswith("@@"):
            in_hunk = True
        elif not in_hunk:
            if raw.startswith(("new file mode 120000", "new mode 120000", "old mode 120000")):
                cur["symlink"] = True
            elif raw.startswith(("new file mode 100755", "new mode 100755")):
                cur["executable"] = True
            elif raw.startswith(("Binary files ", "GIT binary patch")):
                cur["binary"] = True
        elif raw.startswith("+"):
            cur["added"] += 1
            cur["added_bytes"] += len(raw.encode("utf-8", "replace"))
            cur["lines"].append(raw[1:])
        elif raw.startswith("-"):
            cur["removed"] += 1
    return files


def _hidden(text: str) -> tuple[bool, bool]:
    """(has a bidi control, has any other invisible format character)."""
    bidi = any(ch in BIDI for ch in text)
    other = any(unicodedata.category(ch) == "Cf" and ch not in BIDI for ch in text)
    return bidi, other


def facts(diff: str) -> dict:
    """The facts and the verdict a change earns from them. Integers, booleans and enums only."""
    files = parse(diff)
    lines = sum(f["added"] + f["removed"] for f in files)
    paths = [f["path"] for f in files]
    sensitive = [p for p in paths if any(rx.search(p) for rx in SENSITIVE)]
    src = any(SOURCE.search(p) and not TEST.search(p) for p in paths)
    tests = any(TEST.search(p) for p in paths)
    bidi = other = comment = False
    for f in files:
        for text in f["lines"] + [f["path"]]:
            b, o = _hidden(text)
            bidi, other = bidi or b, other or o
        if f["path"].endswith((".md", ".markdown")):
            comment = comment or any("<!--" in text for text in f["lines"])
    out = {
        "files": len(files),
        "lines": lines,
        "size": bucket(lines),
        "touches_sensitive": bool(sensitive),
        "touches_workflows": any(p.startswith(".github/") for p in paths),
        "binary_files": sum(f["binary"] for f in files),
        "oversize_files": sum(f["added_bytes"] > MAX_BYTES_PER_FILE for f in files),
        "symlinks": sum(f["symlink"] for f in files),
        "executable_files": sum(f["executable"] for f in files),
        "source_without_tests": src and not tests,
        "bidi_characters": bidi,
        "invisible_characters": other,
        "markdown_comments": comment,
    }
    out["hard_fail"] = hard_reasons(out)
    out["flags"] = flag_reasons(out)
    out["verdict"] = "blocked" if out["hard_fail"] else ("needs-human" if out["flags"] else "ok")
    out["sensitive_paths"] = sensitive[:20]
    return out


def hard_reasons(f: dict) -> list[str]:
    """Reasons that fail the required check. Fixed strings, never text from the pull request."""
    found = []
    if f["size"] == "XL":
        found.append("change is 1000 lines or more")
    if f["oversize_files"]:
        found.append("a file adds more than 1 MB")
    if f["symlinks"]:
        found.append("a symbolic link")
    if f["bidi_characters"]:
        found.append("text-direction control characters")
    return found


def flag_reasons(f: dict) -> list[str]:
    """Reasons a person must look. They do not fail the check."""
    pairs = (
        (f["size"] == "L", "change is 300 lines or more"),
        (f["touches_workflows"], "touches .github/"),
        (
            f["touches_sensitive"] and not f["touches_workflows"],
            "touches scripts, build or dependency files",
        ),
        (f["binary_files"] > 0, "binary file"),
        (f["executable_files"] > 0, "file made executable"),
        (f["source_without_tests"], "source changed without a test"),
        (f["invisible_characters"], "invisible characters in added text"),
        (f["markdown_comments"], "hidden comment in added markdown"),
    )
    return [why for hit, why in pairs if hit]


def summary(f: dict) -> str:
    rows = [
        f"- size {f['size']} ({f['lines']} lines, {f['files']} files)",
        f"- verdict `{f['verdict']}`",
    ]
    rows += [f"- hard fail: {why}" for why in f["hard_fail"]]
    rows += [f"- flag: {why}" for why in f["flags"]]
    return "\n".join(rows)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    diff = Path(argv[1]).read_text(encoding="utf-8", errors="replace")
    result = facts(diff)
    if "--json" in argv:
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(result, indent=2) + "\n")
    print(summary(result))
    return 1 if result["hard_fail"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

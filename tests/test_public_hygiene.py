"""The public tree carries no leftovers of private work: old install wording, internal review notes,
commits that are not in this repo,
other product names, 'Claude Code only' claims, and personal paths. Each class lists the few files
where a match is legitimate."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import hashlib
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ID = r"[RWEGKDVXPFM][0-9]{1,2}[a-z]?(?:\\.[0-9])?"
HEX = re.compile(r"(?<![\w-])(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w-])")
# Ids that are synthetic fixtures, example output in the docs, or content digests of test data; any
# other long hex string is a leak.
HEX_OK = {
    "d12345678aaaaaa",
    "d12345678bbbbbb",
    "d9999999911111",
    "de832b48b6d1f0a",
    "dfa07abf95e2c81",
    "d1a2b3c4d5e6f70",
    "d53edcf185cad09",
    "d53edcf18",
    "ed25519",  # the name of the signature scheme, which is not an ID
    "aaaa1111",
    "abc123def",
    "bbbb2222",
    "cccc3333",
    "ffff9999",
    "d1a2b3c4d",
    "d00000000",
    "d12345678",
    "d11111111",
    "d00000a01",
    "d00000a02",
    "d00000b01",
    "d00000b02",
    "d0000dead",
    "d0000cafe",
    "d0000feed",
    "d0000f007",
    "d0000e001",
    "d0000e002",
    "d0000aaaa",
    "abcdef0001",
    "abcdef0002",
    "abcdef0003",
    "abcdef05",
    "abc0000",
    "abc1234",
    "abc12345",
    "3f2b8c1e",
    "de832b48b",
    "e0d2bec",
    "e0d2beb",
    "a1b2c3d",
    "6f1c2a4e9b",
    "abcdef0123",
    "abcdef12345",
    "0c3e13a891d44d1a",
    "dfa07abf9",
    "dbfe88caf",
    "df977113d",
    "d417595af",
    "8473eed0",
    "fb5c9484",
    "f13bb490",
    "6f1c2a4e",
    "0d3b4f8e",
    "9a571b2c",
    "24be29e",
    "691b053",
    "8386f75",
    "d02fd227e",
    "705a5a7aade9f6609b1c2a7c81c49fdacdba04a8",
    "62d38bb76f5f4be6414109b57f4f4320fec1094b",
    "749005d79bc0d8abbd9a5e32919ef6dcac06f100",
    "078dc050a8dafccf4d74b0c156e225eac6978d38",
    "a9f1a44c48ebf466a5537467c82f0bb33c5fadca",
    "a1e918cbafee8c22c86038b5860df034f159ff02",
    "ea75dd0869d402f3e5f5844f56aefb89808b5d62",
}
# A GitHub Actions step pinned to a public release commit, with its version beside it.
ACTION_PIN = re.compile(r"^\s*(- )?uses: [\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")


def public_pin(name: str, line: str) -> bool:
    return name.startswith(".github/workflows/") and bool(ACTION_PIN.match(line))


NAME_HASHES = {
    "4cd0e04d35604afcb42fe41441b32ce5073ca949b596d499e453da667b80a540",
    "229affc8c07d7be44a07aa345310a8d1a7506234e8d40c697440175e5533ca6d",
    "52fe440ae87b395cc46438ee9275fcadc0f98a048161345f53d6b0038976a6f5",
    "32a0530cddb20e874e91a652edb5319aac656b047ef0f88ca67c6cdecc47c913",
    "f16be8328f930fd6efdd6d06237ce1d2229f99bcabd3b649208ccef76bc30b17",
    "1ca0acf49daa83f03a8377850e4d2785a724ff62c9cff30aa4fdf9f7e9124e7c",
    "4bf4906d9d8a0df51ca7a1bf8801b2f069b595f82dbb1d4e2994a79fd1f89ff6",
    "422747271a119ce7ece4fc95f2a55e9368be7e804e7c2e49f8925fa7eabf311b",
    "4b0d7f59fd93b3c0e42c86c0c87158c2e6e4f209edf4f194db11fbf8bcbd716b",
}
# SHA-256 of names that must not appear anywhere (earlier product names, other projects and people's
# names); hashes, so this file does not spell them.
WORD = re.compile(r"[a-z0-9]+")


def names_in(line: str) -> list[str]:
    return [
        w
        for w in WORD.findall(line.lower())
        if hashlib.sha256(w.encode()).hexdigest() in NAME_HASHES
    ]


CLASSES = {
    "install wording": (
        re.compile(
            r"(?:every|all) projects? by default|Read every project|bare `?tabstop install`?"
        ),
        {"tests/test_public_hygiene.py"},
    ),
    "internal review notes": (
        re.compile(
            r"codex-l\d|codex[- ]free-review|Codex(?:'s)? (?:code |final "
            r"|whole|review|round)|\breview ?[0-9]\b|rp-l\d|\bL[1-5]\b(?!\w)|lead decision|erratum"
            r"|\bV[0-9] \(|read-path spec|\blanes? L"
            r"|Codex(?:'s)? ?(?:r[0-9]|[0-9]\b|second|final)|\breview(?:ed)? "
            r"?(?:finding|round|[0-9])|\bround ?[0-9]|\bone test per "
            r"finding|\b(?:second|code|final) review\b|\bfindings? [0-9]\b|def "
            r"test_[pr][0-9]_|class (?:Final|Review)\w*(?:Review|Fixes)|\bfrozen "
            r"(?:baseline|tests?|oracle|spec)"
            r"|\bdeclared (?:change|residual)|\bGate [A-Z][0-9]|\bleads? (?:said|asked|call)",
            re.I,
        ),
        {"tests/test_public_hygiene.py"},
    ),
    "design notes and requirement ids": (
        re.compile(
            r"\bspec(?: section|'s|:)|\bthe spec\b|\(spec [A-Za-z§]|\bspec §|§|design "
            r"notes?|read-path (?:spec|rebuild)"
            r"|(?:#|\"\"\"|\(|[\"'`])\s*(?:"
            + ID
            + r")(?:[,/ :)]|$)|\b(?:"
            + ID
            + (
                r")(?: rule| "
                r"step)\b|\b(?:R4a|R9|K3|D1-D14)\b|\b[RWEGKDVXPFM][0-9]{1,2}[a-z]\b(?!\w)"
                r"|\b[A-Z]{4,}-v[0-9]+\b|readpath-l[0-9]|\bT[0-9]-T[0-9]\b|\bSection "
                r"[0-9]+\b"
            )
        ),
        {"tests/test_public_hygiene.py"},
    ),
    "requirement labels and breadcrumbs": (
        re.compile(
            r"\w_[a-z][0-9]+[a-z]?[0-9]*\b|\b[A-Z][0-9]+[a-z][0-9]*\b"
            r"|#[^\n]*\([a-e]\)(?:\s*[,+:]|\s*$)|\([a-e]\)\+\([a-e]\)|\bmeasured "
            r"before\b|\b(?:the |earlier )red\b|\bred cases?\b"
            r"|\brule [0-9]\b|\b[a-z_]+\.py:[0-9]+\b|\bharness bug\b|\bhidden-flip "
            r"residual\b|\bresidual:"
        ),
        {"tests/test_public_hygiene.py"},
    ),
    "private commits": (
        re.compile(
            r"(?:red on|commit|@|since|before|\bon|\bat) "
            r"\(?(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b|[a-z-]+@[0-9a-f]{7,40}\b|OLD = "
            r"\"[0-9a-f]{7,40}\""
        ),
        {"tests/test_public_hygiene.py"},
    ),
    "claude only": (
        re.compile(r"Claude Code only|only Claude Code|Claude Code-only", re.I),
        {"tests/test_public_hygiene.py"},
    ),
    "personal paths": (
        # the README's author line names the maker on purpose, so only that spelling is allowed
        re.compile(r"/home/(?!me/|user/)\w|/Users/(?!x/)\w|yateesh(?!/tabstop| R\])", re.I),
        {"NOTICE", "pyproject.toml", "tests/test_name.py", "tests/test_public_hygiene.py"},
    ),
}
SKIP_SUFFIX = (".gif", ".cast", ".tsb")  # .tsb: an encrypted bundle, binary


def tracked(legacy=False):
    done = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
    )
    if done.returncode == 0:
        # a test's scratch folder (a prefix, a dash, eight random characters) comes and goes while
        # other tests run, so it is neither read nor counted
        out = [n for n in done.stdout.split("\n") if not re.match(r"\.?[a-z]+-[a-z0-9_]{8}/", n)]
    # an extracted source archive has no git: walk it, so the checks never pass on an empty list
    else:
        out = [
            str(p.relative_to(ROOT))
            for p in ROOT.rglob("*")
            if p.is_file()
            and not {".git", "__pycache__", "dist", "build"} & set(p.parts)
            and not any(part.endswith(".egg-info") for part in p.parts)
        ]
    found = [
        n
        for n in out
        if n
        and (legacy or not n.startswith("tests/legacy/"))
        and n != "LICENSE"
        and not n.endswith(SKIP_SUFFIX)
        and not n.startswith("tests/data/age_cctv/")  # third-party vectors, read as data only
    ]
    assert found, "no files to check"
    return found


class PublicHygiene(unittest.TestCase):
    def test_no_leftovers_by_class(self):
        files = tracked()
        everything = tracked(legacy=True)
        for label, (pattern, allowed) in CLASSES.items():
            files_here = (
                everything
                if label
                in (
                    "internal review notes",
                    "design notes and requirement ids",
                    "requirement labels and breadcrumbs",
                )
                else files
            )
            hits = []
            for name in files_here:
                if name in allowed:
                    continue
                try:
                    lines = (ROOT / name).read_text(errors="replace").splitlines()
                except OSError:
                    continue
                hits += [
                    f"{name}:{n}: {line.strip()[:90]}"
                    for n, line in enumerate(lines, 1)
                    if pattern.search(line) and not public_pin(name, line)
                ]
            self.assertEqual(hits, [], f"{label}: {len(hits)} hit(s)\n" + "\n".join(hits[:40]))

    def test_no_product_names_anywhere(self):
        hits = []
        for name in tracked(legacy=True):
            try:
                lines = (ROOT / name).read_text(errors="replace").splitlines()
            except OSError:
                continue
            hits += [
                f"{name}:{n}" for n, line in enumerate(lines, 1) if names_in(line) or names_in(name)
            ]
        self.assertEqual(
            hits, [], "earlier product names or other project names:\n" + "\n".join(hits[:40])
        )

    def test_no_unknown_hex_ids(self):
        hits = []
        for name in tracked():
            if name == "tests/test_public_hygiene.py":
                continue
            for n, line in enumerate((ROOT / name).read_text(errors="replace").splitlines(), 1):
                hits += [
                    f"{name}:{n}: {m.group()}"
                    for m in HEX.finditer(line)
                    if m.group() not in HEX_OK and not public_pin(name, line)
                ]
        self.assertEqual(hits, [], "hex ids that are not known fixtures:\n" + "\n".join(hits[:40]))

    def test_no_internal_file_names(self):
        bad = [
            n
            for n in tracked()
            if re.search(r"(^|/)test_(?:l|k)\d|_l\d[a-z]?\.py$|_findings_[ab]\.py$", n)
        ]
        self.assertEqual(bad, [])


class FixedText(unittest.TestCase):
    """Example notes in program text come from one fixed list, and no word of a test store or of
    the owner's own private word list is in any program text."""

    NOTE_LINE = re.compile(r"`(tabstop \w+: [^`]+)`")

    def instruction_texts(self):
        import sys

        sys.path.insert(0, str(ROOT / "src"))
        from tabstop.hooks import session

        return {"hooks": session.NOTE_INSTRUCTION}

    def source_strings(self):
        import ast

        for path in sorted((ROOT / "src" / "tabstop").rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    yield path.relative_to(ROOT).as_posix(), node.value

    def test_store_canaries_never_in_fixed_text(self):
        import os

        canary = re.compile(r"cnry\d\d|hunter2|\b(?:bold|rtl|link)\d\d\b", re.I)
        words = []
        path = os.environ.get("TABSTOP_PRIVATE_WORDS", "")
        if path and Path(path).is_file():
            words = [w.strip().lower() for w in Path(path).read_text().splitlines() if w.strip()]
        from tabstop.core import examples

        bodies = [(f"examples {kind}", text) for kind, text in examples.EXAMPLES]
        bodies += list(self.instruction_texts().items()) + list(self.source_strings())
        for name, text in bodies:
            with self.subTest(name=name):
                self.assertIsNone(canary.search(text), text[:80])
                lowered = text.lower()
                for word in words:
                    self.assertNotIn(word, lowered, f"{name} holds a private word")

    def test_examples_from_fixed_list(self):
        import sys

        sys.path.insert(0, str(ROOT / "src"))
        from tabstop.core import examples, textclean

        listed = {f"tabstop {kind}: {text}" for kind, text in examples.EXAMPLES}
        for kind, text in examples.EXAMPLES:
            self.assertEqual(
                textclean.flags(text, kind), [], f"the {kind} example breaks the style"
            )
        for name, text in self.instruction_texts().items():
            for line in self.NOTE_LINE.findall(text):
                if "<" in line or line.split(": ", 1)[1].startswith("what"):
                    continue  # a format with a placeholder, not an example
                with self.subTest(name=name, line=line):
                    self.assertIn(line, listed)
        self.assertIn("tabstop decided: ", " ".join(self.instruction_texts().values()))


if __name__ == "__main__":
    unittest.main()

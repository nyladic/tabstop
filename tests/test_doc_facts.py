"""The public docs state the same facts as the code. Each fact is read from its one source in the
code (a constant or a structure parsed with ast, pyproject.toml or the CI workflow) and from every
doc place that states it, and the two must agree. A doc place is pinned by its wording: when the
wording changes the test says so, rather than passing because it no longer finds the sentence.
CHANGELOG.md records past releases and is not checked."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "tabstop"
DOCS = (
    "README.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    *sorted(str(p.relative_to(ROOT)) for p in (ROOT / "docs").glob("*.md")),
)
WORDS = {
    w: n
    for n, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve".split()
    )
}
# A run of backticked items, as docs list commands: `a`, `b` and `c`.
LIST = r"((?:`[^`]+`(?: \(without `[^`]+`\))?(?:, | and ))+`[^`]+`)"


def tree(relative: str) -> ast.Module:
    return ast.parse((SRC / relative).read_text())


def constant(relative: str, name: str):
    """The value of a module-level constant, read without importing the module."""
    for node in tree(relative).body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"src/tabstop/{relative} no longer defines {name}")


def number(text: str):
    text = text.replace(",", "").lower()
    if text in WORDS:
        return WORDS[text]
    return float(text) if "." in text else int(text)


def version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def stated(path: str, pattern: str) -> list[tuple[str, tuple]]:
    """Every place in one doc the pattern matches, as ("path:line", groups)."""
    text = (ROOT / path).read_text()
    return [
        (f"{path}:{text.count(chr(10), 0, m.start()) + 1}", m.groups())
        for m in re.finditer(pattern, text, re.MULTILINE)
    ]


def items(listed: str) -> list[str]:
    """The command names of a backticked list, dropping options such as --conflicts."""
    return [i.split()[0] for i in re.findall(r"`([^`]+)`", listed) if not i.startswith("-")]


class Facts(unittest.TestCase):
    def setUp(self):
        self.wrong: list[str] = []

    def pinned(self, path: str, pattern: str) -> list[tuple[str, tuple]]:
        found = stated(path, pattern)
        if not found:
            self.wrong.append(
                f"{path} no longer states this in the form {pattern!r}: update the matcher in "
                "tests/test_doc_facts.py to the new wording"
            )
        return found

    def everywhere(self, pattern: str) -> list[tuple[str, tuple]]:
        return [hit for path in DOCS for hit in stated(path, pattern)]

    def agree(self, fact: str, hits, read, code_value, source: str) -> None:
        for where, groups in hits:
            doc_value = read(groups)
            if doc_value != code_value:
                self.wrong.append(
                    f"{where} states {fact} as {doc_value!r}, the code has {code_value!r} "
                    f"({source})"
                )

    def verdict(self) -> None:
        self.assertFalse(self.wrong, "docs and code disagree:\n" + "\n".join(self.wrong))


class SchemaVersion(Facts):
    def test_the_migration_range_is_the_one_in_the_code(self):
        latest = constant("store/schema.py", "SCHEMA_VERSION")
        steps = sorted(
            int(node.name.removeprefix("upgrade_"))
            for node in tree("store/migrations.py").body
            if isinstance(node, ast.FunctionDef) and re.fullmatch(r"upgrade_\d+", node.name)
        )
        self.assertEqual(steps[-1], latest, "the last upgrade_N is not SCHEMA_VERSION")
        pattern = r"`upgrade_(\d+)` \.\.\. `upgrade_(\d+)`"
        self.pinned("docs/architecture.md", pattern)
        self.agree(
            "the migration range",
            self.everywhere(pattern),
            lambda g: (int(g[0]), int(g[1])),
            (steps[0], steps[-1]),
            "store/migrations.py upgrade_N, store/schema.py SCHEMA_VERSION",
        )
        self.verdict()


class StoredText(Facts):
    def test_the_stored_text_limit_is_stored_chars(self):
        limit = constant("core/clip.py", "STORED_CHARS")
        patterns = (
            r"(?:text|line) over ([\d,]+) characters",
            r"(?:stored|kept) as its first ([\d,]+)",
            r"(?:stored|kept|cut) to ([\d,]+) characters",
        )
        self.pinned("README.md", patterns[0])
        self.pinned("docs/reference.md", patterns[0])
        self.pinned(
            "docs/reference.md", r"Commands are stored [^.]* (?:kept|cut) to ([\d,]+) characters"
        )
        for pattern in patterns:
            self.agree(
                "the stored text limit",
                self.everywhere(pattern),
                lambda g: number(g[0]),
                limit,
                "core/clip.py STORED_CHARS",
            )
        self.verdict()


class PrivacyWords(unittest.TestCase):
    def test_privacy_pages_say_hooks_give_context_to_claude_code(self):
        for path in ("docs/privacy.md", "SECURITY.md", "README.md"):
            text = " ".join((ROOT / path).read_text().split())
            self.assertIn("recent messages to the Claude Code session", text, path)
            self.assertNotIn("so no text of yours goes to one", text, path)

    def test_export_claims_stay_as_narrow_as_what_export_does(self):
        for path in ("README.md", "docs/privacy.md", "docs/reference.md"):
            text = " ".join((ROOT / path).read_text().split())
            self.assertIn("keep secrets out of", text, path)
        for path in ("README.md", "CHANGELOG.md", "docs/privacy.md", "docs/reference.md"):
            text = " ".join((ROOT / path).read_text().split())
            for wide in ("holds no path, user name or secret", "holds no messages, paths or test"):
                self.assertNotIn(wide, text, path)

    def test_messages_are_said_to_be_stored_whole(self):
        for path in ("README.md", "CHANGELOG.md", "docs/reference.md"):
            self.assertIn("Conversation messages are stored whole", (ROOT / path).read_text(), path)


def install_timeouts() -> dict[str, float]:
    """The timeout `install` writes for each hook event, from its (event, command, seconds) loop."""
    for node in ast.walk(tree("cli/commands/install.py")):
        if isinstance(node, ast.FunctionDef) and node.name == "install":
            for loop in ast.walk(node):
                if isinstance(loop, ast.For) and isinstance(loop.iter, ast.Tuple):
                    rows = ast.literal_eval(loop.iter)
                    return {event: seconds for event, _, seconds in rows}
    raise AssertionError("cli/commands/install.py install() no longer loops over its hooks")


class HookLimits(Facts):
    def test_watchdog_limits_and_install_timeouts(self):
        hooks = constant("hooks/entry.py", "HOOKS")
        dog = {event: seconds for event, seconds, _, _ in hooks.values()}
        for relative, name, event in (
            ("hooks/session.py", "HOOK_HARD_SECONDS", "SessionStart"),
            ("hooks/prompt.py", "PROMPT_HARD_SECONDS", "UserPromptSubmit"),
            ("hooks/catchup.py", "STOP_HARD_SECONDS", "Stop"),
        ):
            self.assertEqual(constant(relative, name), dog[event], f"{relative} {name}")
        killed = install_timeouts()
        source = "hooks/entry.py HOOKS, cli/commands/install.py install()"
        for label, event in (
            ("session start", "SessionStart"),
            ("each prompt", "UserPromptSubmit"),
            ("the end of a reply", "Stop"),
        ):
            self.agree(
                f"the {event} watchdog and timeout",
                self.pinned(
                    "docs/design.md", rf"^- {label} at ([\d.]+) seconds, against ([\d.]+)$"
                ),
                lambda g: (number(g[0]), number(g[1])),
                (dog[event], killed[event]),
                source,
            )
        self.agree(
            "the watchdogs of session start, prompt and stop",
            self.pinned(
                "docs/architecture.md",
                r"its own watchdog of ([\d.]+) seconds for session start, ([\d.]+) for a prompt "
                r"and for stop",
            ),
            lambda g: (number(g[0]), number(g[1]), number(g[1])),
            (dog["SessionStart"], dog["UserPromptSubmit"], dog["Stop"]),
            source,
        )
        self.verdict()


def fixed_sentences() -> tuple[set[str], set[str]]:
    """The failure and time-out sentences a hook can print: the HOOKS table, and every string
    constant of hooks/guard.py, which holds only fixed failure sentences."""
    hooks = constant("hooks/entry.py", "HOOKS")
    failed = {failure for _, _, failure, _ in hooks.values() if failure}
    late = {timeout for _, _, _, timeout in hooks.values() if timeout}
    for node in tree("hooks/guard.py").body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            sentence = node.value.value
            assert sentence.startswith("Tabstop "), f"hooks/guard.py: {sentence!r} is no sentence"
            failed.add(sentence)
    return failed, late


class FixedSentences(Facts):
    def test_the_count_and_text_of_the_fixed_sentences(self):
        failed, late = fixed_sentences()
        source = "hooks/entry.py HOOKS, hooks/guard.py"
        self.agree(
            "the fixed sentences (all, failure, time-out)",
            self.pinned(
                "docs/architecture.md",
                r"There are (\w+) fixed sentences, (\w+) for a failure and (\w+) for a time-out",
            ),
            lambda g: tuple(number(n) for n in g),
            (len(failed | late), len(failed), len(late)),
            source,
        )
        for where, (sentence,) in self.everywhere(r"\"(Tabstop (?:could not|ran out)[^\"]*)\""):
            if sentence not in failed | late:
                self.wrong.append(f"{where} quotes {sentence!r}, which no hook prints ({source})")
        for pattern, kind, sentences in (
            (r"a fixed failure sentence such as \"([^\"]+)\"", "failure", failed),
            (r"the watchdog's fixed sentence, such as \"([^\"]+)\"", "time-out", late),
        ):
            for where, (sentence,) in self.pinned("docs/architecture.md", pattern):
                if sentence not in sentences:
                    self.wrong.append(f"{where} gives {sentence!r} as a {kind} sentence")
        self.verdict()


def python_versions() -> tuple[list[str], str, list[str], str]:
    """The classifiers and requires-python of pyproject.toml, the CI suite's matrix and the
    Windows smoke test's version. Read by their exact lines: tomllib is 3.11+ and yaml is no
    dependency."""
    project = (ROOT / "pyproject.toml").read_text()
    classifiers = re.findall(
        r'^\s*"Programming Language :: Python :: (3\.\d+)",$', project, re.MULTILINE
    )
    requires = re.search(r'^requires-python = ">=(3\.\d+)"$', project, re.MULTILINE)
    workflow = (ROOT / ".github" / "workflows" / "test.yml").read_text()
    jobs = dict(re.findall(r"^  ([\w-]+):\n((?:(?:    .*)?\n)+)", workflow, re.MULTILINE))
    matrix = re.search(r"^\s+python: (\[.*\])$", jobs["test"], re.MULTILINE)
    windows = re.search(r'python-version: "(3\.\d+)"', jobs["windows-smoke"])
    assert requires and matrix and windows, "pyproject.toml or test.yml changed shape"
    return classifiers, requires[1], ast.literal_eval(matrix[1]), windows[1]


class PythonVersions(Facts):
    def test_the_versions_claimed_are_the_versions_tested(self):
        classifiers, oldest, tested, windows = python_versions()
        self.assertEqual(classifiers, tested, "pyproject classifiers and the CI matrix differ")
        self.assertEqual(oldest, min(tested, key=version), "requires-python is not the oldest")
        span = (tested[0], tested[-1])
        source = "pyproject.toml, .github/workflows/test.yml"
        for path in ("README.md", "CONTRIBUTING.md", "docs/reference.md", "docs/architecture.md"):
            self.pinned(path, r"Python (3\.\d+) or newer")
        self.agree(
            "the oldest Python",
            self.everywhere(r"Python (3\.\d+) or newer"),
            lambda g: g[0],
            oldest,
            source,
        )
        self.pinned("README.md", r"Python (3\.\d+) to (3\.\d+)")
        for pattern in (
            r"Python (3\.\d+)–(3\.\d+)",
            r"Python (3\.\d+) to (3\.\d+)",
        ):
            self.agree("the Pythons tested", self.everywhere(pattern), tuple, span, source)
        pattern = r"Python ((?:3\.\d+, )*3\.\d+) and (3\.\d+)"
        self.pinned("docs/architecture.md", pattern)
        self.pinned("docs/reference.md", pattern)
        self.agree(
            "the Pythons tested",
            self.everywhere(pattern),
            lambda g: [*g[0].split(", "), g[1]],
            tested,
            source,
        )
        for path, pattern in (
            ("README.md", r"Windows gets a smoke test on (3\.\d+)"),
            ("docs/architecture.md", r"smoke test on Windows with Python (3\.\d+)"),
        ):
            self.agree(
                "the Windows smoke test's Python",
                self.pinned(path, pattern),
                lambda g: g[0],
                windows,
                source,
            )
        self.verdict()


def command_names() -> list[str]:
    """The commands `tabstop --help` and the parser know: the keys of cli/help.py COMMANDS."""
    for node in tree("cli/help.py").body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "COMMANDS":
            return [key.value for key in node.value.keys]
    raise AssertionError("cli/help.py no longer defines COMMANDS")


class CommandList(Facts):
    def test_the_reference_lists_every_command_once(self):
        commands = command_names()
        text = (ROOT / "docs" / "reference.md").read_text()
        start = text.index("\n## Commands\n")
        section = text[start : text.index("\n### ", start)]
        listed = re.findall(r"^- `tabstop ([a-z]+(?:-[a-z]+)*)", section, re.MULTILINE)
        line = text.count("\n", 0, start) + 2
        if sorted(listed) != sorted(commands):
            self.wrong.append(
                f"docs/reference.md:{line} lists the commands {sorted(listed)}, the code has "
                f"{sorted(commands)} (cli/help.py COMMANDS)"
            )
        self.verdict()

    def test_every_command_a_doc_names_exists(self):
        known = {
            *command_names(),
            *constant("hooks/entry.py", "HOOKS"),
            "help",  # run() answers `tabstop help [<command>]` before parsing
            "version",
        }
        note_types = set(constant("render/notes.py", "TYPE_WORDS").values())
        for where, (word, colon) in self.everywhere(r"`tabstop ([a-z]+(?:-[a-z]+)*)(:?)"):
            if word not in known and not (colon and word in note_types):
                self.wrong.append(
                    f"{where} names the command `tabstop {word}`, which the code does not have "
                    "(cli/help.py COMMANDS)"
                )
        self.verdict()


class Calls:
    """A static call graph of the package: a function reaches every function it names, resolved
    through the imports of its module (lazy imports included)."""

    def __init__(self):
        self.modules = {}
        for path in SRC.rglob("*.py"):
            parts = list(path.relative_to(SRC.parent).with_suffix("").parts)
            package = parts[-1] == "__init__"
            name = ".".join(parts[:-1] if package else parts)
            self.modules[name] = (ast.parse(path.read_text()), package)
        self.defs = {
            (module, node.name): node
            for module, (body, _) in self.modules.items()
            for node in body.body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
        }
        self.aliases = {module: self.imports(module) for module in self.modules}

    def imports(self, module: str) -> dict[str, tuple]:
        body, package = self.modules[module]
        found = {}
        for node in ast.walk(body):
            if isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    parts = module.split(".")[: None if package else -1]
                    parts = parts[: len(parts) - node.level + 1]
                    base = ".".join([*parts, *([node.module] if node.module else [])])
                for alias in node.names:
                    full = f"{base}.{alias.name}"
                    found[alias.asname or alias.name] = (
                        ("module", full) if full in self.modules else ("def", (base, alias.name))
                    )
        return found

    def named(self, module: str, node: ast.AST) -> set[tuple[str, str]]:
        out = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Name):
                kind, target = self.aliases[module].get(child.id, ("def", (module, child.id)))
                if kind == "def":
                    out.add(target)
            elif isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name):
                kind, target = self.aliases[module].get(child.value.id, ("", ""))
                if kind == "module":
                    out.add((target, child.attr))
        return out & self.defs.keys()

    def reaches(self, module: str, node: ast.AST, goal: set) -> bool:
        seen, todo = set(), list(self.named(module, node))
        while todo:
            key = todo.pop()
            if key in goal:
                return True
            if key not in seen:
                seen.add(key)
                todo.extend(self.named(key[0], self.defs[key]))
        return False


def model_commands() -> set[str]:
    """The commands whose dispatch in cli/main.py reaches a function that runs `claude`: one
    holding an argument list that starts with "claude". `getattr(module, command)` dispatches to
    the function named after each command of its branch."""
    calls = Calls()
    goal = {
        key
        for key, node in calls.defs.items()
        if any(
            isinstance(child, (ast.List, ast.Tuple))
            and child.elts
            and isinstance(child.elts[0], ast.Constant)
            and child.elts[0].value == "claude"
            for child in ast.walk(node)
        )
    }
    assert goal, "no function holds an argument list starting with claude"
    main = "tabstop.cli.main"
    found = set()
    for node in ast.walk(calls.modules[main][0]):
        if not (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name)
            and node.test.left.id == "command"
        ):
            continue
        listed = ast.literal_eval(node.test.comparators[0])
        branch = ast.Module(body=node.body, type_ignores=[])
        for command in [listed] if isinstance(listed, str) else listed:
            if calls.reaches(main, branch, goal):
                found.add(command)
                continue
            for call in ast.walk(branch):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Name)
                    and call.func.id == "getattr"
                    and isinstance(call.args[1], ast.Name)
                    and call.args[1].id == "command"
                ):
                    _, module = calls.aliases[main][call.args[0].id]
                    if (module, command) in calls.defs and calls.reaches(
                        module, calls.defs[module, command], goal
                    ):
                        found.add(command)
    return found


class ModelCommands(Facts):
    pass


def terminal_only() -> set[str]:
    """The commands cli/main.py `guarded` refuses without a terminal: PERSON_ONLY, and every
    command its own `command == "x"` or `command in (...)` clauses name."""
    names = set(constant("cli/help.py", "PERSON_ONLY"))
    for node in ast.walk(tree("cli/main.py")):
        if isinstance(node, ast.FunctionDef) and node.name == "guarded":
            for test in ast.walk(node):
                if (
                    isinstance(test, ast.Compare)
                    and isinstance(test.left, ast.Name)
                    and test.left.id == "command"
                    and isinstance(test.comparators[0], (ast.Constant, ast.Tuple))
                ):
                    found = ast.literal_eval(test.comparators[0])
                    names |= {found} if isinstance(found, str) else set(found)
    return names


class TerminalOnly(Facts):
    def test_the_commands_that_need_a_terminal(self):
        self.agree(
            "the commands that run only from a terminal",
            self.pinned("docs/reference.md", rf"{LIST} run only when their input is a terminal"),
            lambda g: sorted(items(g[0])),
            sorted(terminal_only()),
            "cli/help.py PERSON_ONLY, cli/main.py guarded",
        )
        self.verdict()


# Single numbers a doc states, each with its one constant: (fact, source file, constant names,
# [(doc, pattern whose groups are the constants in order)]).
NUMBERS = (
    (
        "the card's length",
        "render/card.py",
        ("CARD_CHARS",),
        [
            (
                "docs/architecture.md",
                r"prints the card, a short block \(aimed at ([\d,]+) characters",
            ),
            ("docs/reference.md", r"The card stays within ([\d,]+) characters"),
            ("docs/reference.md", r"Each session gets a card aimed at ([\d,]+) characters"),
        ],
    ),
    (
        "a message ID's shown length",
        "store/refs.py",
        ("SHORT_REF",),
        [
            ("docs/reference.md", r"A message ID is shown as its first (\d+) characters"),
        ],
    ),
    (
        "the shortest ID prefix",
        "store/refs.py",
        ("MIN_PREFIX",),
        [
            ("docs/reference.md", r"take any unique prefix of at least (\d+)"),
        ],
    ),
    (
        "the results search shows of each kind",
        "render/search.py",
        ("LISTED",),
        [
            ("docs/reference.md", r"instead of the first (\d+) of each kind"),
            ("docs/reference.md", r"then messages, up to (\d+) of each kind"),
        ],
    ),
    (
        "the commits status shows",
        "render/status.py",
        ("COMMITS_SHOWN",),
        [("docs/reference.md", r"and the (\d+) newest commits")],
    ),
    (
        "the decisions and rules status shows",
        "render/status.py",
        ("NOTES_SHOWN",),
        [("docs/reference.md", r"the (\d+) newest decisions and rules")],
    ),
    (
        "the days a project counts as active",
        "render/facts.py",
        ("ACTIVE_DAYS",),
        [("docs/reference.md", r"appear only for a project active in the last (\d+) days")],
    ),
)


class DocEndings(Facts):
    def test_the_docs_endings_are_the_code_list(self):
        """The maintainer's rule: the endings that make an edit a docs edit, which needs no test."""
        endings = list(constant("core/proof.py", "DOC_ENDINGS"))
        pattern = (
            r"file ending alone, compared without case\. The endings are "
            r"((?:`\.\w+`(?:, | and ))+`\.\w+`)"
        )
        self.pinned("docs/reference.md", pattern)
        self.pinned("docs/design.md", pattern)
        self.agree(
            "the docs endings",
            self.everywhere(pattern),
            lambda g: re.findall(r"`(\.[^`]+)`", g[0]),
            endings,
            "core/proof.py DOC_ENDINGS",
        )
        self.verdict()


class Numbers(Facts):
    def test_each_number_is_its_constant(self):
        for fact, relative, names, places in NUMBERS:
            code = tuple(constant(relative, name) for name in names)
            for path, pattern in places:
                self.agree(
                    fact,
                    self.pinned(path, pattern),
                    lambda g: tuple(number(n) for n in g),
                    code,
                    f"{relative} {', '.join(names)}",
                )
        self.verdict()

    def test_the_commit_limits_are_the_ones_commitlint_enforces(self):
        workflow = (ROOT / ".github" / "workflows" / "commitlint.yml").read_text()
        title = re.findall(r'"\$\{#TITLE\}" -gt (\d+) \]', workflow)
        self.assertEqual(len(title), 1, "commitlint.yml changed shape")
        self.agree(
            "the PR title limit",
            self.pinned("CONTRIBUTING.md", r"^- Title at most (\d+) characters"),
            lambda g: g[0],
            title[0],
            ".github/workflows/commitlint.yml",
        )
        self.verdict()


class ReleaseDocClaims(unittest.TestCase):
    """Wording the last review found untrue stays out, and the corrected wording stays in."""

    def test_reference_claims_match_the_code(self):
        text = (ROOT / "docs" / "reference.md").read_text()
        self.assertNotIn("names any others it can find", text)
        self.assertIn("`--json --rich` keeps `replacement_version`", text)
        self.assertIn("to message results in `search`", text)

    def test_the_reference_says_how_codex_trust_and_moving_a_project_work(self):
        text = (ROOT / "docs" / "reference.md").read_text()
        flat = " ".join(text.split())
        # the code that records trust after a person at a terminal says yes, and the export and
        # import commands: the reference may not deny either
        self.assertIn("def trusted_after_asking", (SRC / "cli/commands/codex.py").read_text())
        self.assertIn("def export", (SRC / "cli/commands/transfer.py").read_text())
        self.assertNotIn("only after you review and trust it with `/hooks` in Codex", flat)
        self.assertNotIn("Codex runs a hook only after you trust it with `/hooks`", flat)
        self.assertNotIn("yes, through hooks you trust with `/hooks`", flat)
        self.assertNotIn("There is no move or backup command yet", flat)
        self.assertIn("after it shows the three hooks and you say yes at your terminal", flat)
        moved = next(
            line for line in text.splitlines() if line.startswith("- **A moved folder starts")
        )
        self.assertIn("`tabstop export`", moved)
        self.assertIn("`tabstop import`", moved)

    def test_the_privacy_docs_say_what_is_hidden_and_what_is_not(self):
        privacy = (ROOT / "docs" / "privacy.md").read_text()
        security = (ROOT / "SECURITY.md").read_text()
        self.assertIn("including email addresses", privacy)
        self.assertIn("email addresses", security)

    def test_the_privacy_doc_limits_the_path_claim_to_reader_program_json(self):
        privacy = (ROOT / "docs" / "privacy.md").read_text()
        self.assertIn("In reader program JSON (`--json` without `--rich`), notes", privacy)
        self.assertIn("Screens and `--json --rich` show a path in a note as you wrote it", privacy)
        self.assertNotIn(
            "Notes, commits, test commands and problems also hide folder paths", privacy
        )

    def test_the_privacy_docs_say_the_masker_is_not_a_full_scanner(self):
        for name in ("docs/privacy.md", "SECURITY.md", "README.md"):
            text = (ROOT / name).read_text()
            with self.subTest(name):
                self.assertIn("not a full secret scanner", text)
                self.assertIn("unusual form", text)

    def test_the_empty_states_name_no_single_tool(self):
        for name in ("render/overview.py", "cli/output.py"):
            self.assertNotIn("Claude Code session", (SRC / name).read_text())


if __name__ == "__main__":
    unittest.main()

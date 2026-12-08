"""The output lint: every route in tests/lint_routes.py runs against the text
canary store, and its whole output is checked.

- No raw payload appears anywhere, in any route, in any form (textcanary.RAW).
- Every canary the route names appears in its exact cleaned form.
- Program prose keeps the composed-string rules: no `()` or two brackets in a row, no doubled
  full stop or comma, no colon or semicolon inside a sentence, no line that ends in
  spaces and no label with nothing after it.
- Every command, flag and hook event of the real parser appears in some route.

A failure prints one line per class, such as `double bracket in status`.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import itertools
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

import lint_routes
import textcanary
from tabstop.render.text import cells
from textcanary import CANARIES, RAW, clean

TIME = re.compile(r"\b\d{1,2}:\d{2}\b")
URL = re.compile(r"\b[a-z]+://\S+")
TICKS = re.compile(r"`[^`\n]*`")
COMMIT = re.compile(
    r"\b(?:feat|fix|docs|chore|refactor|test|perf|style|build|ci|revert)(?:\([^)\s]*\))?!?: "
)  # a Conventional Commit subject keeps its colon
NOTE_SYNTAX = re.compile(r"\btabstop (?:now|decided|todo|rule|ask|idea|done|dropped): ")
ARGPARSE = ("usage: ", "options:", "examples:", "positional arguments:")
CANARY_WORDS = re.compile(r"\b(?:cnry|bold|rtl|link)\d\d\b|password=\[redacted\]")


def canary_forms(key: str) -> list[str]:
    key, _, profile = key.partition("@")
    source, _, end = key.partition(".")
    first, last = CANARIES[source]
    ends = {"first": [first], "last": [last]}.get(end, [first, last])
    return [(textcanary.full if profile == "full" else clean)(number) for number in ends]


def folded(text: str) -> str:
    return " ".join(text.split())


def prose_breaches(name: str, text: str) -> list[str]:
    """The composed-string rules on one route's text output."""
    found = []
    lines = text.split("\n")
    for line in lines:
        if line != line.rstrip():
            found.append(
                f"line ends in spaces in {name}: {line.strip()[:60]!r}, ends {line[-24:]!r}"
            )
        if line.lstrip().startswith(ARGPARSE):  # argparse's own headings, as test_plain_prose
            continue
        bare = TICKS.sub("x", URL.sub("x", TIME.sub("x", COMMIT.sub("x ", line))))
        bare = NOTE_SYNTAX.sub("x ", CANARY_WORDS.sub("x", bare))  # stored reply text
        if re.search(r"\(\s*\)|\)\s*\(", bare):
            found.append(f"double bracket in {name}: {line.strip()[:60]!r}")
        if re.search(r"(?<!\.)\.\.(?!\.)|,\s*,|\s[.,](?:\s|$)", bare):
            found.append(f"doubled punctuation in {name}: {line.strip()[:60]!r}")
        if re.search(r";|[^\s:]:(?:\s|$)", bare):
            found.append(f"colon or semicolon in {name}: {line.strip()[:60]!r}")
    return found


def raw_breaches(name: str, text: str, allows: tuple[str, ...] = ()) -> list[str]:
    found = [
        f"raw payload {piece!r} in {name}" for piece in RAW if piece in text and piece not in allows
    ]
    escaped = ("\\u202e", "\\u2066", "\\u2069", "\\u001b")
    found += [f"raw payload {piece} in {name}" for piece in escaped if piece in text.lower()]
    return found


def shown_breaches(name: str, text: str, shows: tuple[str, ...]) -> list[str]:
    # a narrow screen cuts a long word and ends the piece with a hyphen
    flat = folded(text) + "\n" + folded(re.sub(r"-\n\s*", "", text))
    return [
        f"missing canary {key} {form!r} in {name}"
        for key in shows
        for form in canary_forms(key)
        if form not in flat
    ]


MARKED = re.compile("\ufdd0[^\ufdd1]*\ufdd1")
MARKS = "\ufdd0\ufdd1"
ID = r"(?:[a-z][0-9a-f]{8}|[0-9a-f]{7,9}|cnry-s1-\d+)"  # note, commit and message IDs
DAY = r"(?:\d{1,2} [A-Z][a-z]{2}|today|yesterday)"
ID_AND_DAY = re.compile(rf"[ \t]+(?:{ID}(?:[ \t]+{DAY})?|{DAY})(?=[ \t]*$)", re.M)
MESSAGE_IDS = re.compile(r"\bcnry-s\d+(?:-\d+)?\b|\b[a-z][0-9a-f]{8}\b")
SGR = re.compile(r"\x1b\[[0-9;]*m")  # Tabstop's own colour and bold on a terminal
CANARY = re.compile(r"cnry\d\d")
# Routes that change the store or the time, so a second run is not the same screen.
CHANGES = {"forget", "unforget", "erase", "install", "uninstall"}
CHANGES |= {"agents", "agents json"}  # they say how long ago a run was, to the second


def unmarked(text: str) -> str:
    """The output with every marked user-text span gone, so only program text is left."""
    return MARKED.sub("x", text)


def words_of(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def shingles(text: str) -> set[str]:
    """Every run of two or three words in the text that is six characters or longer."""
    found = words_of(text)
    runs = [
        " ".join(found[at : at + size]) for size in (2, 3) for at in range(len(found) - size + 1)
    ]
    # a two-word run made only of words the program itself prints cannot be told from its prose
    vocabulary = program_vocabulary()
    return {
        run
        for run in runs
        if len(run) >= 6 and (run.count(" ") == 2 or not set(run.split()) <= vocabulary)
    }


VOCABULARY: set[str] = set()


def program_vocabulary() -> set[str]:
    """Every word, of any length, in Tabstop's own source strings."""
    if not VOCABULARY:
        import ast

        from textcanary import ROOT

        for path in (ROOT / "src" / "tabstop").rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    VOCABULARY.update(words_of(node.value))
    return VOCABULARY


def program_words() -> set[str]:
    """Every word of six or more characters that Tabstop's own source text holds, so a stored
    word found outside the marks is one the program could not have printed itself."""
    import ast

    from textcanary import ROOT

    found: set[str] = set()
    for path in (ROOT / "src" / "tabstop").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found |= {word for word in words_of(node.value) if len(word) >= 6}
    return found


PROGRAM_WORDS: set[str] = set()


def stored_words(db) -> set[str]:
    """Each word of six or more characters in a stored prose value that the program never says,
    marked with a leading space so it cannot meet a three-word run."""
    global PROGRAM_WORDS  # noqa: PLW0603 (read once per run, the source does not change)
    PROGRAM_WORDS = PROGRAM_WORDS or program_words()
    found = set()
    for span in stored_spans(db):
        found |= {" " + word for word in span.split() if len(word) >= 6}
    return {word for word in found if word[1:] not in PROGRAM_WORDS}


def stored_spans(db) -> set[str]:
    """The three-word runs of every raw value in every user-text column the scan lists, and each
    short value of six or more characters whole, so a one-word leak is found too."""
    import text_inventory
    import text_scan

    # Names and paths are printed as named, so only the prose columns are compared.
    prose = {
        tuple(key.split("."))
        for (kind, key), source in text_inventory.SOURCES.items()
        if kind == "sql" and source.profile != "LABEL"
    }
    spans: set[str] = set()
    for table, columns in text_scan.TEXT_COLUMNS.items():
        if table == "events_search":
            continue
        for column in (one for one in columns if (table, one) in prose):
            try:
                rows = db.execute(f"SELECT {column} FROM {table}").fetchall()
            except Exception:  # a column an older store does not have
                continue
            for (value,) in rows:
                text = str(value or "")
                spans |= shingles(text)
                if 6 <= len(text) <= 40 and " " not in text and CANARY.search(text):
                    spans.add(text.lower())
    return spans


def bare_screen(text: str) -> str:
    """A lint-mode screen without its marks and colours, to compare with the plain one."""
    return SGR.sub("", text.replace(MARKS[0], "").replace(MARKS[1], ""))


def check(
    route: lint_routes.Route,
    text: str,
    plain: str | None = None,
    spans: frozenset[str] | set[str] = frozenset(),
) -> list[str]:
    """The checks on one route. `text` ran in lint mode, with cleaned user text between marks,
    and `plain` is the same route without lint mode."""
    bare = bare_screen(text)
    found = raw_breaches(route.name, bare, route.allows) + shown_breaches(
        route.name, bare, route.shows
    )
    if SECRET_CASE.search(bare):
        found.append(f"transformed secret in {route.name}")
    program = unmarked(text)
    # A stored value outside the marks did not go through the cleaner. The user's own arguments
    # are echoed as typed, and the reader program keeps its own contract, so neither counts.
    typed = set(CANARY.findall(" ".join(route.argv)))
    if '"contract": 2' not in text:
        found += [
            f"unclassified user text in {route.name}: {line.strip()[:60]!r}"
            for line in program.split("\n")
            if set(CANARY.findall(line)) - typed
        ]
    if '"contract": 2' not in text:  # a run of a stored value's words outside the marks
        typed = " ".join(route.argv)
        typed_runs = shingles(typed) | set(words_of(typed)) | {" " + w for w in words_of(typed)}
        ids_gone = MESSAGE_IDS.sub(" ", program)  # an ID names a row, it is not its words
        whole = {span for span in spans if " " not in span and span in program.lower()}
        # a single stored word of six or more characters the program never says
        present = set(words_of(ids_gone))
        whole |= {word for word in spans if word.startswith(" ") and word[1:] in present}
        leaked = sorted((shingles(ids_gone) & set(spans) | whole) - typed_runs)
        found += [f"unclassified stored text in {route.name}: {run!r}" for run in leaked[:3]]
    if plain is not None and route.name not in CHANGES and plain != bare and '"as_of"' not in bare:
        first = next(
            (pair for pair in zip(plain.split("\n"), bare.split("\n")) if pair[0] != pair[1]),
            (plain[-60:], bare[-60:]),
        )
        found.append(
            f"lint mode changed the screen in {route.name}, {first[0]!r} became {first[1]!r}"
        )
    if not route.json:
        found += prose_breaches(route.name, program)
    return found


SECRET_CASE = re.compile(r"(?i)hunter2|retnuh|aHVudGVyMg")  # case, reversed and base64 forms


def parser_surface() -> set[str]:
    from tabstop.cli import main

    _, subs = main.build_parser()
    surface = set()
    for name, sub in subs.items():
        surface.add(name)
        for action in sub._actions:
            surface.update(f"{name} {flag}" for flag in action.option_strings if flag != "-h")
    surface.discard("help")
    return {item for item in surface if not item.endswith(" --help")}


def route_surface() -> set[str]:
    covered = set()
    for route in lint_routes.ROUTES:
        if not route.argv or route.argv[0].startswith("-"):
            continue
        command = route.argv[0]
        covered.add(command)
        covered.update(f"{command} {flag}" for flag in (*route.argv[1:], *route.covers))
    return covered


class RoutesCoverParser(unittest.TestCase):
    def test_every_command_and_flag_has_a_route(self):
        missing = sorted(parser_surface() - route_surface())
        self.assertEqual(missing, [], "add a route for each")

    def test_every_hook_event_has_a_route(self):
        names = {route.argv[0] for route in lint_routes.ROUTES if route.argv}
        self.assertTrue(set(lint_routes.HOOK_EVENTS) <= names)


def missing_pairs(routes, pairs) -> list[tuple[str, ...]]:
    """Each listed flag combination that no single route runs together."""
    return [
        pair
        for pair in pairs
        if not any(r.argv and r.argv[0] == pair[0] and set(pair[1:]) <= set(r.argv) for r in routes)
    ]


class RoutesRunWhatTheyName(unittest.TestCase):
    def test_every_listed_flag_pair_runs_together(self):
        self.assertEqual(missing_pairs(lint_routes.ROUTES, lint_routes.PAIRS), [])

    def test_a_pair_split_across_routes_fails(self):
        """A mutant table runs each flag alone, so both are covered and the pair is not."""
        split = (
            lint_routes.Route("a", ("search", "x", "--json")),
            lint_routes.Route("b", ("search", "x", "--rich")),
        )
        self.assertEqual(
            missing_pairs(split, (("search", "--json", "--rich"),)),
            [("search", "--json", "--rich")],
        )

    def test_every_route_names_canaries_or_says_why_not(self):
        bare = [r.name for r in lint_routes.ROUTES if not r.shows and not r.why]
        self.assertEqual(bare, [])

    def test_no_flag_is_credited_without_running(self):
        self.assertEqual([r.name for r in lint_routes.ROUTES if r.covers], [])

    def test_an_untested_flag_pair_fails_coverage(self):
        """A mutant table that drops a route leaves its flag uncovered."""
        kept = [r for r in lint_routes.ROUTES if r.name != "install codex"]
        saved = lint_routes.ROUTES
        lint_routes.ROUTES = tuple(kept)
        try:
            self.assertIn("install --codex", parser_surface() - route_surface())
        finally:
            lint_routes.ROUTES = saved


def unreleased(text: str) -> str:
    """The body of the `## [Unreleased]` section, or "" when there is none."""
    found = re.search(r"(?m)^## \[Unreleased\][ \t]*$", text)
    if not found:
        return ""
    stop = re.search(r"(?m)^## ", text[found.end() :])
    end = found.end() + stop.start() if stop else len(text)
    return text[found.end() : end].strip("\n")


class UnreleasedChangelog(unittest.TestCase):
    """`update changes` prints a released section as prose. The [Unreleased] section becomes one at
    the release, so it is held to the same text rules before then."""

    ROOT = Path(__file__).resolve().parent.parent

    def breaches(self, text: str) -> list[str]:
        from tabstop.core import changelog

        body = unreleased(text)
        return prose_breaches("unreleased", changelog.plain(body, 80))

    def test_the_unreleased_section_of_the_repository_is_plain_prose(self):
        text = (self.ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertEqual(self.breaches(text), [])

    def test_a_colon_inside_a_sentence_in_unreleased_fails(self):
        text = "## [Unreleased]\n\n- It starts no timer: a hook stuck.\n\n## [0.4.0] - 2026-12-06\n"
        self.assertEqual(len(self.breaches(text)), 1)

    def test_a_semicolon_in_unreleased_fails(self):
        text = "## [Unreleased]\n\n- One thing; another thing.\n"
        self.assertEqual(len(self.breaches(text)), 1)

    def test_a_why_label_in_unreleased_fails(self):
        text = "## [Unreleased]\n\n- It does a thing. Why: a person asked.\n"
        self.assertEqual(len(self.breaches(text)), 1)

    def test_a_reason_in_words_passes(self):
        text = "## [Unreleased]\n\n- It does a thing. The reason is that a person asked.\n"
        self.assertEqual(self.breaches(text), [])

    def test_a_bad_line_in_a_released_section_is_not_read_as_unreleased(self):
        text = "## [Unreleased]\n\n- Fine.\n\n## [0.4.0] - 2026-12-06\n\n- Bad: line.\n"
        self.assertEqual(self.breaches(text), [])

    def test_no_unreleased_section_is_nothing_to_check(self):
        self.assertEqual(self.breaches("## [0.4.0] - 2026-12-06\n\n- Bad: line.\n"), [])


class LintCatchesMutants(unittest.TestCase):
    """Each mutant output must fail the check it targets."""

    route = lint_routes.Route("m", ("status",), ("todo",))

    def good(self) -> str:
        return "\ufdd0" + " ".join(canary_forms("todo")) + "\ufdd1"  # cleaned text is marked

    def test_clean_output_passes(self):
        self.assertEqual(check(self.route, self.good()), [])

    def test_mutants_fail(self):
        first = textcanary.hostile(CANARIES["todo"][0])
        mutants = {
            "missing canary": canary_forms("todo")[0],
            "raw beside cleaned": self.good() + " " + first,
            "wrong profile, stars kept": self.good().replace("bold09", "**bold09**"),
            "clipped canary": self.good()[:-12],
            "secret kept": self.good().replace("[redacted]", "hunter2"),
            "escape kept": self.good() + "\x1b[2J",
            "bidi in json": self.good() + json.dumps("\u202e"),
            "double bracket": self.good() + "\nx (a) (b)",
            "colon in prose": self.good() + "\nTabstop says: hello",
            "trailing spaces": self.good() + "\ncommits     ",
            "transformed secret": self.good() + " HUNTER2",
            "unclassified user text": "\ufdd0" + self.good() + "\ufdd1\nTabstop saw cnry10",
            "unseeded stored field": self.good() + "\nlater the work goes on unmarked",
            "short value": self.good() + "\nbranch cnry77x shown",
            "git subject leak": self.good() + "\nfix(x): cnry23 **bold23** done",
            "argument leak": self.good() + "\nNo project cnry99 \u202ertl99 here",
            "one stored word": self.good() + "\nlast seen zanzibarly",
            "two stored words": self.good() + "\nthen fix zorbly later",
        }
        for name, text in mutants.items():
            with self.subTest(name):
                spans = shingles("so the work goes on unmarked") | {"cnry77x", " zanzibarly"}
                spans |= shingles("fix zorbly")
                self.assertTrue(check(self.route, text, spans=spans), name)


DAY_SEEDS = 20  # night runs set TABSTOP_LINT_SEEDS
SEEDED = tuple(
    route
    for route in lint_routes.ROUTES
    if route.name
    in (
        "status",
        "search notes",
        "search messages",
        "search json",
        "show json",
        "status json",
        "show message",
        "hook",
    )
)


class OutputLint(textcanary.TextCase):
    hook_runs = itertools.count(1)

    def fill(self, part: str, info: dict) -> str:
        for key, value in info.items():
            part = part.replace("{" + key + "}", value)
        return part

    def ids(self) -> dict:
        def note(kind: str) -> str:
            first = clean(CANARIES[kind][0]).split()[0]
            row = self.db.execute(
                "SELECT ref FROM note_rows WHERE text LIKE ?", (f"{first}%",)
            ).fetchone()
            return row[0] if row else "missing"

        message = self.db.execute("SELECT ref FROM event_rows WHERE text LIKE 'cnry01%'").fetchone()
        hook = {"session_id": "cnry-hook", "cwd": self.folder}
        return {
            "todo": note("todo"),
            "decided": note("decided"),
            "message": message[0] if message else "missing",
            "folder": self.folder,
            "hook": json.dumps({**hook, "hook_event_name": "SessionStart", "source": "startup"}),
            "prompt": json.dumps({**hook, "hook_event_name": "UserPromptSubmit", "prompt": "x"}),
            "stop": json.dumps({**hook, "hook_event_name": "Stop"}),
        }

    def run_any(self, route: lint_routes.Route, info: dict, lint: bool = False) -> str:
        argv = [self.fill(part, info) for part in route.argv]
        stdin = self.fill(route.stdin, info)
        # each run is a new Claude Code session, so no run is another copy of the last one's hook
        stdin = stdin.replace("cnry-hook", f"cnry-hook-{next(self.hook_runs)}")
        process = subprocess.Popen(
            [sys.executable, str(textcanary.ROOT / "tabstop.py"), *argv],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.folder,
            env=self.env(lint),
        )
        try:
            out, err = process.communicate(
                stdin.encode(), timeout=4 if route.name == "watch" else 60
            )
        except subprocess.TimeoutExpired:
            process.kill()
            out, err = process.communicate()
        text = (out + b"\n" + err).decode("utf-8", "replace")
        if route.argv and route.argv[0] in lint_routes.HOOK_EVENTS:
            text = "\n".join(hook_context(line) for line in text.split("\n"))
        return text

    def lint(self, routes, variant: str = "") -> list[str]:
        self.build_text_store(variant)
        info = self.ids()
        spans = stored_spans(self.db) | stored_words(self.db)
        found = []
        for route in routes:
            plain = None if route.name in CHANGES else self.run_any(route, info)
            text = self.run_any(route, info, lint=True)
            if plain is not None and plain != bare_screen(text):
                # a relative age such as "3 min ago" can turn between the two runs on a slow
                # machine, so the plain screen is taken once more after the lint run
                plain = self.run_any(route, info)
            found += check(route, text, plain, spans)
        return found

    def report(self, found: list[str]) -> None:
        classes: dict[str, str] = {}
        for line in found:
            classes.setdefault(line.split(" in ")[0], line)
        self.assertEqual(sorted(found), [], "\n" + "\n".join(sorted(classes.values())))

    def test_seeds(self):
        """Each seed plants another secret shape, run on the routes that show every source."""
        count = int(os.environ.get("TABSTOP_LINT_SEEDS") or DAY_SEEDS)
        found = []
        for seed in range(1, count):  # seed 0 is the full route table in test_every_route
            with self.subTest(seed=seed):
                textcanary.SEED = seed
                try:
                    self.setUp()
                    # night runs set the count and take the whole table, day runs the routes
                    # that show every source
                    routes = lint_routes.ROUTES if os.environ.get("TABSTOP_LINT_SEEDS") else SEEDED
                    found += [f"{line}, seed {seed}" for line in self.lint(routes)]
                finally:
                    textcanary.SEED = 0
        self.report(found)

    def test_store_variants(self):
        """The routes that show every source, on a rewritten transcript, a half-written last
        line and a schema 9 store upgraded in place."""
        found = []
        for variant in ("rewritten", "partial", "schema9"):
            with self.subTest(variant=variant):
                self.setUp()
                found += [f"{line}, {variant}" for line in self.lint(lint_routes.ROUTES, variant)]
        self.report(found)

    def test_widths(self):
        """The routes that show every source, on a terminal 40, 80 and 120 columns wide."""
        self.build_text_store()
        info = self.ids()
        found = []
        for columns in (40, 80, 120):
            for route in lint_routes.ROUTES:
                # hooks answer Claude Code in JSON with no terminal, and routes that change the
                # store or wait on time are run once by test_every_route
                if not route.argv or route.argv[0] in lint_routes.HOOK_EVENTS:
                    continue
                if route.name in CHANGES:  # they change the store, so they run once in the table
                    continue
                text = self.run_tty(route, info, columns)
                # a narrow screen puts a note's ID and day beside its first line, so the lint
                # reads the note's words without them
                words = ID_AND_DAY.sub("", text)
                found += [f"{line}, width {columns}" for line in check(route, words)]
                found += [
                    f"too wide in {route.name}, width {columns}: {line.strip()[:50]!r}"
                    for line in SGR.sub("", text).split("\n")
                    # JSON is one line, and standup is plain lines made for pasting into chat
                    if cells(line) > max(columns, 40)
                    and not route.json
                    and route.argv[0] != "standup"
                    and not line.lstrip().startswith(ARGPARSE)  # argparse lays out its own usage
                ]
        self.report(found)

    def run_tty(self, route: lint_routes.Route, info: dict, columns: int) -> str:
        """The route on a pseudo-terminal of the given width, in lint mode."""
        import fcntl
        import pty
        import select
        import struct
        import termios

        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, columns, 0, 0))
        env = {**self.env(lint=True), "COLUMNS": str(columns), "TERM": "xterm"}
        process = subprocess.Popen(
            [
                sys.executable,
                str(textcanary.ROOT / "tabstop.py"),
                *[self.fill(p, info) for p in route.argv],
            ],
            stdin=subprocess.DEVNULL,
            stdout=slave,
            stderr=slave,
            cwd=self.folder,
            env=env,
            close_fds=True,
        )
        os.close(slave)
        data = b""
        while True:
            ready, _, _ = select.select([master], [], [], 30)
            if not ready:
                break
            try:
                chunk = os.read(master, 65536)
            except OSError:
                break
            if not chunk:
                break
            data += chunk
        process.wait(timeout=30)
        os.close(master)
        # a terminal ends lines with \r\n, and macOS's can add a second \r, as in \r\r\n
        return re.sub(r"\r+\n", "\n", data.decode("utf-8", "replace"))

    def test_every_route(self):
        found = self.lint(lint_routes.ROUTES)
        if os.environ.get("TABSTOP_LINT_OUT"):  # the whole list, for whoever fixes it
            Path(os.environ["TABSTOP_LINT_OUT"]).write_text("\n".join(sorted(found)) + "\n")
        self.report(found)


def hook_context(line: str) -> str:
    """A hook answers with JSON for Claude Code, and the lint reads the text it carries."""
    try:
        return json.loads(line)["hookSpecificOutput"]["additionalContext"]
    except (ValueError, KeyError, TypeError):
        return line


if __name__ == "__main__":
    unittest.main()

"""Read test runs from commands and output: what runs tests, and what each run came to.

A result is the weakest thing the evidence supports. `passed` and `failed` come from the tool's own
error flag, and only when the test was the only command. `output says passed` and `output says
failed` come from a runner's exact summary line when a chain or pipe hides the exit status.
Everything else is `unclear`: a run never shows as passed without evidence.
"""

import itertools
import os
import re
import shlex
from typing import Any

from tabstop.core import secrets
from tabstop.core.clip import STORED_CHARS, stored
from tabstop.core.textclean import overwrite

TAIL = 20000  # characters of a result kept for reading its summary
COMMAND_WIDTH = STORED_CHARS
SHOWN = 5
SECRET = secrets.SECRET  # the one pattern source
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\s*\1(?=\s|$)", re.S)
OPERATOR = re.compile(r"\|\||&&|;|\||\n|(?<![>&])&(?![>&])")
ENV = re.compile(r"^(?:[A-Za-z_]\w*=(?:\"[^\"]*\"|'[^']*'|\S*)\s+)+")
# Commands that run the rest of their line: options that take a value, options that stand alone, and
# the word before the command.
LIMIT = (
    ("-k", "--kill-after", "-s", "--signal"),
    r"--(?:kill-after|signal)=\S+|--preserve-status|--foreground|-v|--verbose",
    r"\d+(?:\.\d+)?[smhd]?",
)
WRAPPERS = {
    "timeout": LIMIT,
    "gtimeout": LIMIT,
    "nice": (("-n", "--adjustment"), r"-\d+|--adjustment=\S+", ""),
    "ionice": (("-c", "--class", "-n", "--classdata"), r"-[cn]\d", ""),
    "env": (
        ("-u", "--unset", "-C", "--chdir"),
        r"-i|--ignore-environment|--(?:unset|chdir)=\S+",
        "",
    ),
    "flock": (
        ("-w", "--timeout"),
        r"-[sxeunoF]|--(?:shared|exclusive|nonblock|nb|close|no-fork)",
        r"[^<>].*",
    ),
    "stdbuf": (("-i", "-o", "-e"), r"-[ioe]\w+", ""),
    "nohup": ((), "", ""),
    "time": ((), r"-p", ""),
}
SHELL_WORD = re.compile(r"""(?:[^\s"']+|"[^"]*"|'[^']*')+""")
PY = r"(?:uv run |poetry run )?python3?(?:\.\d+)?(?: -\S+)*"
RUNNERS = (
    ("unittest", re.compile(PY + r" -m unittest\b")),
    (
        "pytest",
        re.compile(r"(?:uv run |poetry run )?(?:pytest|py\.test)\b|" + PY + r" -m pytest\b"),
    ),
    ("go", re.compile(r"go test\b")),
    ("cargo", re.compile(r"cargo(?: \+\S+)? test\b")),
    ("npm", re.compile(r"(?:npm|yarn|pnpm)(?: run)? test\b")),
    ("jest", re.compile(r"(?:npx |yarn |pnpm exec )?jest\b")),
    ("vitest", re.compile(r"(?:npx |yarn |pnpm exec )?vitest\b")),
    ("rspec", re.compile(r"(?:bundle exec )?rspec\b")),
    ("make", re.compile(r"make(?: -\S+)* test\b")),
    ("mvn", re.compile(r"(?:\./)?mvnw?(?: -\S+)* test\b")),
)
ANY_RUNNER = re.compile("|".join(pattern.pattern for _, pattern in RUNNERS))
GENERIC = ("npm", "make")  # these run any runner, so any summary that is exact counts
CHAINED = ("", "&&", ";", "\n")
MARKER = re.compile(
    r"(?im)^(?:exit|rc|status|code)\W{0,3}(\d+)\s*$"
)  # a whole line, so words inside test output never count
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
PYTEST_LINE = re.compile(
    r"(?m)^(?:=+ )?((?:\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?"
    r"|rerun)(?:, | and )?)+) in [\d.]+s(?: \([\d:]+\))?(?: =+)?$"
)
UNITTEST_LINE = re.compile(
    r"(?m)^Ran \d+ tests? in [\d.]+s[ \t]*\n(?:[ \t]*\n)?(OK|FAILED)\b"
)  # the blank line goes when a filter such as grep dropped it
JEST_LINE = re.compile(r"(?m)^\s*Tests:?\s+(.*)$")
RSPEC_LINE = re.compile(r"(?m)^\d+ examples?, (\d+) failures?")
CARGO_LINE = re.compile(r"(?m)^test result: (ok|FAILED)\.")
MVN_LINE = re.compile(r"(?m)^\[(?:INFO|ERROR)\] BUILD (SUCCESS|FAILURE)")
GO_PACKAGE = re.compile(r"(?m)^(ok|FAIL)\s+(\S+)")
GO_FAIL = re.compile(r"(?m)^(?:FAIL\b|--- FAIL)")
FAILED_NAME = re.compile(
    r"(?m)^(?:FAILED (?P<pytest>\S+::\S+)|(?:FAIL|ERROR): (?P<unittest>\w+) \("
    r"|\s*--- FAIL: (?P<go>\S+))"
)
RESULTS = ("passed", "failed", "output says passed", "output says failed", "unclear")


LABELS = {
    "passed": "passed",
    "failed": "failed",
    "output says passed": "passed (from output)",
    "output says failed": "failed (from output)",
    "unclear": "no result in output",
}
REDIRECTION = re.compile(r"""("[^"]*"|'[^']*')|\s*(?:\d*>>?|&>>?)\s*(?:&\d+|[^\s;|&]+)""")
TRIMMED_PIPE = re.compile(r"(?:tail|head)(?:\s+-[nc]?\s*\d+|\s+-\d+)?\s*$")


def label(result: str, command: str = "") -> str:
    """A stored result in plain words for a person.

    Display only: what is stored, and what counts as passed, is unchanged. A result that is not
    clear says why when the command itself shows it: its output was sent to a file, so none is in
    the transcript.
    """
    if result == "unclear" and sends_output_to_file(command):
        return "output went to a file"
    return LABELS.get(result, result)


def sends_output_to_file(command: str) -> bool:
    """Whether the command sends its standard output to a file (> file, >> file, &> file).

    The transcript then holds none of it. 2>&1, anything to /dev/null and a redirect of errors alone
    do not count.
    """
    for found in REDIRECTION.finditer(command):
        word = found.group(0).strip()
        if (
            not found.group(1)
            and re.match(r"(?:1?>>?|&>>?)", word)
            and not re.search(r"&\d+$|/dev/null$", word)
        ):
            return True
    return False


def display_command(command: str) -> str:
    """The command as a person reads it.

    Redirections (2>&1, > file, >> file) and a closing `| tail` or `| head` only shape the output,
    so they go.

    Display only; the stored command and the pass/fail rules never see this. A command that would
    come out empty is kept.
    """
    kept = [
        (op, REDIRECTION.sub(lambda found: found.group(1) or "", step))
        for op, step in split_steps(command)
    ]
    while len(kept) > 1 and kept[-1][0] == "|" and TRIMMED_PIPE.fullmatch(kept[-1][1].strip()):
        kept.pop()
    shown = ""
    for op, step in kept:
        shown += (f" {op.strip() or ';'} " if op and shown else "") + step.strip()
    return shown.strip() or command


SECRET_WORD = re.compile(f"(?:{secrets.SHAPE.pattern})$")
# Whole words that name a credential or its carrier, so a flag with one of them hides its value
# even when the scanner would call the name a setting, such as --auth-header. Doubt hides.
CREDENTIAL_WORDS = {
    "auth",
    "authorization",
    "authentication",
    "bearer",
    "credential",
    "credentials",
}
CREDENTIAL_WORDS |= {"cookie", "cookies", "jwt"}


# Two words that name a key, found anywhere in a name such as x.api.key.
# Words that open an Authorization value, so the word after one is the token itself.
AUTH_SCHEMES = {"bearer", "basic", "token", "digest", "apikey"}
# Header names that hold a credential. The value after one may be a scheme word and a token.
CREDENTIAL_HEADER = re.compile(
    r"(?i)\b(?:proxy-authorization|authorization|x-api-key|api-key|cookie)\s*:"
)

KEY_PAIRS = {
    f"{first} key" for first in "api access private secret signing encryption auth".split()
} | {"session token"}


def names_a_credential(name: str) -> bool:
    """True when a flag or variable name reads as holding a credential. The scanner decides first,
    then any whole word above does, unless the name opens with a word that turns a setting off or
    asks for one, as in --no-auth. `--author` and `--authority` hold other words and stay."""
    if secrets.key_kind(name) in ("cred", "authkey", "authz", "cookie"):
        return True
    # Split before lowercasing, so camelCase, PascalCase, snake_case, kebab-case and dots all read
    # as words (authHeader is auth and header). Lowercasing first would make it one word.
    words = [word.lower() for word in secrets.WORD.findall(name)]
    if not words or words[0] in secrets.NEUTRAL_FIRST:
        return False
    if CREDENTIAL_WORDS & set(words):
        return True
    return any(" ".join(pair) in KEY_PAIRS for pair in itertools.pairwise(words))


# Short flags that always hold a credential after another credential flag.
SHORT_CREDENTIAL_FLAGS = frozenset({"-p", "-P"})


def strip_secrets(text: str) -> str:
    """The command with every secret-looking value removed whole.

    Arguments are read as a shell reads them, so a quoted value with spaces goes in one piece. A
    line a shell cannot read (an open quote) keeps only the words before the first quote.
    """
    try:
        words = shlex.split(text)
    except ValueError:
        words = text.split()
        quoted = next((at for at, word in enumerate(words) if re.search("[\"']", word)), len(words))
        words = words[:quoted]
    kept, skip = [], False
    for word in words:
        name, equals, _ = word.partition("=")
        flagged = name.startswith("-") and names_a_credential(name)
        if skip:  # the value after a credential flag goes, whatever it looks like, even a dash
            # Only a long credential flag, or a short one listed here, is read as another flag and
            # hides its own value. Any other word, a single dash word too, is the hidden value.
            flagged = (flagged and word.startswith("--")) or name in SHORT_CREDENTIAL_FLAGS
            skip = word.lower() in AUTH_SCHEMES  # a scheme word hides the token after it too
            if not flagged:
                continue
        header = CREDENTIAL_HEADER.search(word)
        if header:  # the header name opens a credential, so its scheme word and token go too
            rest = word[header.end() :].strip().lower()
            skip = not rest or rest in AUTH_SCHEMES
            continue
        if SECRET_WORD.match(word) or word.lower() == "bearer":
            skip = word.lower() == "bearer"
            continue
        if flagged or (equals and names_a_credential(name)):
            skip = flagged and (not equals or word.partition("=")[2].lower() in AUTH_SCHEMES)
            continue
        if SECRET.sub("", word) != word:  # a word holding a secret goes whole, quotes and all
            continue
        kept.append(shlex.quote(word) if re.search(r"\s", word) else word)
    return SECRET.sub("", " ".join(kept))


def split_steps(command: str) -> list[tuple[str, str]]:
    """Split a shell line into (operator before it, step) pieces.

    An operator or newline inside quotes is text, not a step boundary.
    """
    pieces, buf, before, quote, at = [], [], "", "", 0
    while at < len(command):
        char = command[at]
        if char == "\\" and quote != "'" and at + 1 < len(command):
            buf.append(command[at : at + 2])
            at += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        else:
            found = OPERATOR.match(command, at)
            if found:
                pieces.append((before, "".join(buf)))
                buf, before, at = [], found[0], found.end()
                continue
        buf.append(char)
        at += 1
    pieces.append((before, "".join(buf)))
    return pieces


def unwrap(step: str) -> str:
    """The command a step really runs: leading settings and wrappers like timeout or nice go, with
    their own options.

    A wrapper written any way not listed gives an empty step, because a wrong test run is worse than
    a missing one.
    """
    step = ENV.sub("", step)
    while True:
        words = list(SHELL_WORD.finditer(step))
        if not words or words[0][0] not in WRAPPERS:
            return step
        takes_value, stands_alone, before_command = WRAPPERS[words[0][0]]
        at = 1
        while at < len(words) and words[at][0].strip("'\"").startswith("-"):
            if words[at][0] in takes_value:
                at += 2
            elif re.fullmatch(stands_alone, words[at][0]):
                at += 1
            else:
                return ""
        if before_command:
            if at >= len(words) or not re.fullmatch(before_command, words[at][0]):
                return ""
            at += 1
        if at >= len(words):
            return ""
        used = step[: words[at].start()]
        if "\\" in used or used.count("'") % 2 or used.count('"') % 2:
            return ""
        step = step[words[at].start() :]
        if words[0][0] == "env":
            step = ENV.sub("", step)


def recognise(command: str, background: bool = False) -> dict | None:
    """Say whether a Bash command runs tests.

    Returns its stored form (no leading env, some secrets removed, at most 2,000 characters), the
    runner, whether the test is the only command (a leading cd and a redirect are fine), and
    whether an `echo ... $?` right after it reports its status.
    """
    command = HEREDOC.sub(
        lambda found: f"<<{found[1]}", command
    )  # a heredoc's body is text, not commands
    if not ANY_RUNNER.search(command):
        return None  # a runner matches at the start of a step, and every step is in the line
    pieces = split_steps(command)
    background = background or any(
        before == "&" for before, _ in pieces
    )  # a step sent to the background has no result to read
    steps = [(before, unwrap(step.strip())) for before, step in pieces if step.strip()]
    for number, (before, body) in enumerate(steps):
        runner = next((name for name, pattern in RUNNERS if pattern.match(body)), None)
        if not runner:
            continue
        after = steps[number + 1 :]
        marker = (
            len(after) == 1
            and bool(re.match(r"echo\b.*\$\?", after[0][1]))
            and after[0][0] in CHAINED
        )
        alone = (
            not background
            and all(step.startswith("cd ") and sep in CHAINED for sep, step in steps[:number])
            and before in CHAINED
            and (not after or marker)
        )
        shown = stored(" ".join(strip_secrets(body).split()), COMMAND_WIDTH)
        return {"command": shown, "runner": runner, "alone": alone, "marker": alone and marker}
    return None


def _unittest_verdict(text: str) -> str | None:
    found = UNITTEST_LINE.findall(text)
    return ("passed" if found[-1] == "OK" else "failed") if found else None


def _counts_verdict(found: list[str]) -> str | None:
    if found and re.search(r"\d+ (?:failed|errors?)", found[-1]):
        return "failed"
    if found and re.search(r"\d+ passed", found[-1]):
        return "passed"
    return None


def _pytest_verdict(text: str) -> str | None:
    return _counts_verdict(PYTEST_LINE.findall(text))


def _jest_verdict(text: str) -> str | None:
    found = JEST_LINE.findall(text)
    if found and re.search(r"\d+ failed", found[-1]):
        return "failed"
    return "passed" if found and re.search(r"\d+ passed", found[-1]) else None


def _go_verdict(text: str) -> str | None:
    last = {}
    for status, package in GO_PACKAGE.findall(text):
        last[package] = status  # a package run again counts as its last run
    if "FAIL" in last.values() or (not last and GO_FAIL.search(text)):
        return "failed"
    return "passed" if last else None


def _cargo_verdict(text: str) -> str | None:
    found = CARGO_LINE.findall(text)
    return ("failed" if "FAILED" in found else "passed") if found else None


def _rspec_verdict(text: str) -> str | None:
    found = RSPEC_LINE.findall(text)
    return ("passed" if found[-1] == "0" else "failed") if found else None


def _mvn_verdict(text: str) -> str | None:
    found = MVN_LINE.findall(text)
    return ("passed" if found[-1] == "SUCCESS" else "failed") if found else None


SUMMARIES = (
    (("unittest",), _unittest_verdict),
    (("pytest",), _pytest_verdict),
    (("go",), _go_verdict),
    (("cargo",), _cargo_verdict),
    (("jest", "vitest"), _jest_verdict),
    (("rspec",), _rspec_verdict),
    (("mvn",), _mvn_verdict),
)


def summary(runner: str, text: str) -> str | None:
    """The one clear verdict a runner's own final lines give, or None when none or they disagree."""
    text = overwrite(ANSI.sub("", text))  # a progress line counts at its final state
    verdicts = {
        verdict
        for runners, read in SUMMARIES
        if runner in (*runners, *GENERIC)
        if (verdict := read(text))
    }
    return verdicts.pop() if len(verdicts) == 1 else None


def failed_names(text: str) -> list[str]:
    """The names of the failing tests a runner printed, in order and without repeats.

    Reads pytest `FAILED path::name`, unittest `FAIL: name (...)` and go `--- FAIL: Name`.
    """
    names: dict[str, None] = {}
    for found in FAILED_NAME.finditer(overwrite(ANSI.sub("", text))):
        pytest = found["pytest"] and found["pytest"].rsplit("::", 1)[-1].split("[")[0]
        names[found["unittest"] or found["go"] or pytest] = None
    return list(names)


# What a shell prints when a cd fails, as bash, zsh, sh and dash say it.
CD_FAILED = re.compile(
    r"(?m)^(?:.*: )?cd: (?:.*: )?(?:no such file or directory|not a directory|can't cd)",
    re.IGNORECASE,
)


def judge(call, is_error: bool | None, text: str) -> str:
    """What a run came to, from the best evidence it has."""
    if call["marker"]:
        found = MARKER.findall(text)
        if found:
            return "passed" if found[-1] == "0" else "failed"
    elif call["alone"]:
        if CD_FAILED.search(text):  # the cd before the runner failed, so no test ran
            return "unclear"
        if re.match(
            r"Exit code [1-9]", text
        ):  # a refused or interrupted call is also an error, but it ran nothing
            return "failed"
        if is_error is False:
            return "passed"
    said = summary(call["runner"], text)
    return f"output says {said}" if said else "unclear"


# Options that name the folder a runner works in, by runner. "file" options name a file in it.
FOLDER_OPTIONS = {
    "make": {"-C": "folder", "--directory": "folder"},
    "npm": {"--prefix": "folder", "--cwd": "folder", "-C": "folder", "--dir": "folder"},
    "cargo": {"--manifest-path": "file"},
    "unittest": {"-s": "folder", "--start-directory": "folder"},
    "mvn": {"-f": "file", "--file": "file"},
    "jest": {"--rootDir": "folder"},
    "vitest": {"--root": "folder", "--dir": "folder"},
}
# The runners whose bare arguments are test paths, so an absolute one says where the tests are.
PATH_RUNNERS = ("pytest", "unittest", "jest", "vitest", "rspec")
# Options of those runners that take a separate value, which may be a path that holds no tests.
VALUE_OPTIONS = {
    runner: frozenset(names.split())
    for runner, names in {
        "pytest": "--basetemp -p -o -c --confcutdir -k -m --junitxml --junit-xml --cov "
        "--cov-report --cov-config --ignore --ignore-glob --deselect --log-file --html "
        "--override-ini -W --cache-dir --rootdir",
        "unittest": "-k -p --pattern -s --start-directory -t --top-level-directory",
        "jest": "--config -c --outputFile --coverageDirectory --testPathIgnorePatterns "
        "--rootDir -t --testNamePattern",
        "vitest": "--config -c --reporter --outputFile --root --dir -t",
        "rspec": "-r --require -I -e --example --pattern -o --out -f --format",
    }.items()
}
UNKNOWN = object()  # a folder change Tabstop cannot follow
OPENERS = ("do ", "then ", "else ", "{ ")


def _expanded(word: str, folder: str):
    """A cd target as an absolute folder, or UNKNOWN when only the shell could tell (a variable
    other than HOME, a command substitution, a glob, `cd -`, or a relative path from nowhere)."""
    home = os.environ.get("HOME", "")
    for name in ("${HOME}", "$HOME"):
        if word == name or word.startswith(name + "/"):
            word = home + word[len(name) :]
    if word == "~" or word.startswith("~/"):
        word = home + word[1:]
    if not word or word == "-" or re.search(r"[$`*?\[]|^~", word):
        return UNKNOWN
    if not os.path.isabs(word):
        if not folder:
            return UNKNOWN
        word = os.path.join(folder, word)
    return os.path.normpath(word)


def _moved(step: str, folder, stack: list):
    """The folder after one step that is not the test: cd, pushd and popd move it."""
    try:
        words = shlex.split(step)
    except ValueError:
        return UNKNOWN if re.match(r"(cd|pushd|popd)\b", step) else folder
    if not words or words[0] not in ("cd", "pushd", "popd"):
        return folder
    verb, rest = words[0], [word for word in words[1:] if word not in ("-P", "-L", "-e", "--")]
    if verb == "popd":
        return stack.pop() if stack else UNKNOWN
    if folder is UNKNOWN:
        target = _expanded(rest[0], "") if rest else UNKNOWN
    else:
        target = _expanded(rest[0], folder) if rest else _expanded("~", folder)
    if verb == "pushd":
        stack.append(folder)
    return target


TEST_FILE_ENDINGS = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".rb")


def _is_test_file(path: str) -> bool:
    """Whether a test path names a file: a file that is there, or, for a path that is gone, one
    ending like a test file. A folder whose name holds a dot stays a folder."""
    if os.path.isdir(path):
        return False
    return os.path.isfile(path) or path.endswith(TEST_FILE_ENDINGS)


def _runner_folder(runner: str, raw: str, body: str, folder):  # noqa: PLR0912 (one walk)
    """The folder the test step itself names: `env -C dir`, a runner's folder option, or an
    absolute test path. Otherwise the folder it was started in."""
    try:
        raw_words = shlex.split(REDIRECTION.sub(lambda found: found.group(1) or "", raw))
        words = shlex.split(REDIRECTION.sub(lambda found: found.group(1) or "", body))
    except ValueError:
        return folder
    before = raw_words[: max(len(raw_words) - len(words), 0)]
    for at, word in enumerate(before):
        if "env" in before[:at] and word in ("-C", "--chdir") and at + 1 < len(before):
            folder = _expanded(before[at + 1], "" if folder is UNKNOWN else folder)
        elif "env" in before[:at] and word.startswith("--chdir="):
            folder = _expanded(word.split("=", 1)[1], "" if folder is UNKNOWN else folder)
    options = FOLDER_OPTIONS.get(runner, {})
    base = "" if folder is UNKNOWN else folder
    for at, word in enumerate(words):
        name, equals, value = word.partition("=")
        if name in options and (equals or at + 1 < len(words)):
            found = _expanded(value if equals else words[at + 1], base)
            if found is UNKNOWN:
                return UNKNOWN
            return os.path.dirname(found) if options[name] == "file" else found
    if runner in PATH_RUNNERS:
        places = []
        for at, word in enumerate(words):
            path = word.split("::", 1)[0]
            if at and words[at - 1] in VALUE_OPTIONS.get(runner, ()):
                continue  # the value of an option, such as --basetemp, not a test path
            bare = (
                bool(base)
                and bool(path)
                and not path.startswith("-")
                and os.path.exists(os.path.join(base, path))
            )  # a bare name is a test path when it names a file or folder that is there
            if path.startswith(("/", "~/")) or ("/" in path and not path.startswith("-")) or bare:
                found = _expanded(path, base)
                if found is UNKNOWN:
                    return UNKNOWN
                previous = words[at - 1] if at else ""
                if previous.startswith("-") and "=" not in previous and not os.path.exists(found):
                    # it may be the value of an option this list does not know, such as
                    # --junit-prefix, so only a path that is there counts
                    continue
                places.append(os.path.dirname(found) if _is_test_file(found) else found)
        if places:
            # Test paths in several folders share their common folder. Paths in two projects share
            # none that is a project, so the run is filed under no project rather than the first.
            return os.path.commonpath(places) if len(set(places)) == 1 else tuple(places)
    return folder


# Whether a cd target is a folder. A live read asks the filesystem. The re-read of old sessions
# trusts a named folder that is gone now, such as a deleted worktree, because it was there then.
_TRUSTED = [False]


def folder_there(path: str) -> bool:
    return _TRUSTED[0] or os.path.isdir(path)


class trusting_named_folders:
    """While old sessions are read again, count a named cd folder as there, even if it is gone."""

    def __enter__(self) -> None:
        self.before = _TRUSTED[0]
        _TRUSTED[0] = True

    def __exit__(self, *_exc) -> None:
        _TRUSTED[0] = self.before


def run_places(command: str, here: str) -> list[str] | None:  # noqa: PLR0912 (one shell walk)
    """The folder a test command's test step ran in, from the folder the command started in.

    The shell is followed as far as the line shows it: cd, pushd and popd (also inside `( )`, whose
    changes end at its close), `env -C`, a runner's own folder option, and an absolute test path.
    A step in a pipe or sent to the background changes nothing after it. None when the folder
    depends on something only the shell knew, since a run filed under the wrong project is worse
    than a run left out.
    """
    command = HEREDOC.sub(lambda found: f"<<{found[1]}", command)
    pieces = split_steps(command)
    folder: Any = here  # a folder, or UNKNOWN
    saved: list = []
    stack: list = []
    depth, conditional = 0, False
    for number, (before, raw) in enumerate(pieces):
        step = raw.strip()
        if before in (";", "\n") and conditional:
            folder, conditional = UNKNOWN, False
        if re.match(r"(if|while|until|for|case|select)\b", step):
            depth += 1  # inside a branch or a loop a cd may run once, many times or not at all
        if re.match(r"(fi|done|esac)\b", step) or re.search(r"\b(fi|done|esac)\W*$", step):
            depth = max(depth - 1, 0)
        while step.startswith("(") or step.startswith(OPENERS):
            if step.startswith("("):
                saved.append(folder)
                step = step[1:].lstrip()
            else:
                step = step.split(" ", 1)[1].lstrip() if " " in step else ""
        closes = step[len(step.rstrip(") ")) :].count(")")
        step = step.rstrip(") ").strip()
        unsure = before == "||" and not re.match(r"(exit|return)\b", step)
        if unsure and (folder != here or re.match(r"(cd|pushd|popd)\b", step)):
            # A step after || runs only when an earlier one failed, which may have been a cd, so
            # where it runs, and whether its own cd ran, is not known.
            folder = UNKNOWN
        body = unwrap(step)
        runner = next((name for name, pattern in RUNNERS if pattern.match(body)), None)
        if runner:
            found = _runner_folder(runner, step, body, folder)
            if isinstance(found, tuple):
                return list(found)
            return None if found is UNKNOWN or not found else [found]
        after = pieces[number + 1][0] if number + 1 < len(pieces) else ""
        following = pieces[number + 1][1].strip() if number + 1 < len(pieces) else ""
        exits = after == "||" and re.match(r"(exit|return)\b", following)
        if before != "|" and after not in ("|", "&") and not unsure:
            moved = _moved(step, folder, stack)
            if depth and moved != folder:
                moved = UNKNOWN
            if moved is not UNKNOWN and moved != folder and before == "&&":
                # it ran only when the step before it worked, so a step after the chain ends,
                # which runs either way, no longer knows the folder
                conditional = True
            if (
                moved is not UNKNOWN
                and moved != folder
                and after != "&&"
                and not exits
                and not folder_there(moved)
            ):
                # Not chained with &&, the next step runs even when the cd failed, so a folder that
                # is not there leaves the folder unknown.
                moved = UNKNOWN
            folder = moved
        for _ in range(closes):
            folder = saved.pop() if saved else folder
    return None if folder is UNKNOWN or not folder else [folder]

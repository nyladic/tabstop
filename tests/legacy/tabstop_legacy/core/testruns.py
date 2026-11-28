"""Test results: which commands run tests, what each run came to, and how they are stored and shown.

A result is the weakest thing the evidence supports. `passed` and `failed` come from the tool's own error flag, and only when the
test was the only command. `output says passed` and `output says failed` come from a runner's exact summary line when a chain or
pipe hides the exit status. Everything else is `unclear`: a run never shows as passed without evidence."""

import re
import shlex
import sqlite3
from datetime import datetime, timezone

from tabstop_legacy.core.projects import register_scope, is_ignored, is_throwaway, project_id

TAIL = 20000  # characters of a result kept for reading its summary
COMMAND_WIDTH = 80
SHOWN = 5
SECRET = re.compile(r"(?i)(?:\b[\w-]*(?:token|secret|passw(?:or)?d|api[_-]?key|auth\w*)[\w-]*\s*[=:]\s*\S+|--?[\w-]*(?:token|secret|passw(?:or)?d|api[_-]?key)[\w-]*[ =]\S+"
                    r"|\bBearer\s+\S+|\bsk-[A-Za-z0-9_-]{8,}|\bgh[pousr]_\w{8,})")
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\s*\1(?=\s|$)", re.S)
OPERATOR = re.compile(r"\|\||&&|;|\||\n|(?<![>&])&(?![>&])")
ENV = re.compile(r"^(?:[A-Za-z_]\w*=(?:\"[^\"]*\"|'[^']*'|\S*)\s+)+")
# Commands that run the rest of their line: options that take a value, options that stand alone, and the word before the command.
LIMIT = (("-k", "--kill-after", "-s", "--signal"), r"--(?:kill-after|signal)=\S+|--preserve-status|--foreground|-v|--verbose", r"\d+(?:\.\d+)?[smhd]?")
WRAPPERS = {"timeout": LIMIT, "gtimeout": LIMIT,
            "nice": (("-n", "--adjustment"), r"-\d+|--adjustment=\S+", ""),
            "ionice": (("-c", "--class", "-n", "--classdata"), r"-[cn]\d", ""),
            "env": (("-u", "--unset", "-C", "--chdir"), r"-i|--ignore-environment|--(?:unset|chdir)=\S+", ""),
            "flock": (("-w", "--timeout"), r"-[sxeunoF]|--(?:shared|exclusive|nonblock|nb|close|no-fork)", r"[^<>].*"),
            "stdbuf": (("-i", "-o", "-e"), r"-[ioe]\w+", ""),
            "nohup": ((), "", ""),
            "time": ((), r"-p", "")}
SHELL_WORD = re.compile(r"""(?:[^\s"']+|"[^"]*"|'[^']*')+""")
PY = r"(?:uv run |poetry run )?python3?(?:\.\d+)?(?: -\S+)*"
RUNNERS = (
    ("unittest", re.compile(PY + r" -m unittest\b")),
    ("pytest", re.compile(r"(?:uv run |poetry run )?(?:pytest|py\.test)\b|" + PY + r" -m pytest\b")),
    ("go", re.compile(r"go test\b")),
    ("cargo", re.compile(r"cargo(?: \+\S+)? test\b")),
    ("npm", re.compile(r"(?:npm|yarn|pnpm)(?: run)? test\b")),
    ("jest", re.compile(r"(?:npx |yarn |pnpm exec )?jest\b")),
    ("vitest", re.compile(r"(?:npx |yarn |pnpm exec )?vitest\b")),
    ("rspec", re.compile(r"(?:bundle exec )?rspec\b")),
    ("make", re.compile(r"make(?: -\S+)* test\b")),
    ("mvn", re.compile(r"(?:\./)?mvnw?(?: -\S+)* test\b")),
)
GENERIC = ("npm", "make")  # these run any runner, so any summary that is exact counts
CHAINED = ("", "&&", ";", "\n")
MARKER = re.compile(r"(?im)^(?:exit|rc|status|code)\W{0,3}(\d+)\s*$")  # a whole line, so words inside test output never count
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
PYTEST_LINE = re.compile(r"(?m)^(?:=+ )?((?:\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?|rerun)(?:, | and )?)+) in [\d.]+s(?: \([\d:]+\))?(?: =+)?$")
UNITTEST_LINE = re.compile(r"(?m)^Ran \d+ tests? in [\d.]+s[ \t]*\n(?:[ \t]*\n)?(OK|FAILED)\b")  # the blank line goes when a filter such as grep dropped it
JEST_LINE = re.compile(r"(?m)^\s*Tests:?\s+(.*)$")
RSPEC_LINE = re.compile(r"(?m)^\d+ examples?, (\d+) failures?")
CARGO_LINE = re.compile(r"(?m)^test result: (ok|FAILED)\.")
MVN_LINE = re.compile(r"(?m)^\[(?:INFO|ERROR)\] BUILD (SUCCESS|FAILURE)")
GO_PACKAGE = re.compile(r"(?m)^(ok|FAIL)\s+(\S+)")
GO_FAIL = re.compile(r"(?m)^(?:FAIL\b|--- FAIL)")
RESULTS = ("passed", "failed", "output says passed", "output says failed", "unclear")


LABELS = {"passed": "passed", "failed": "failed", "output says passed": "passed (from output)",
          "output says failed": "failed (from output)", "unclear": "no result in output"}
REDIRECTION = re.compile(r"""("[^"]*"|'[^']*')|\s*(?:\d*>>?|&>>?)\s*(?:&\d+|[^\s;|&]+)""")
TRIMMED_PIPE = re.compile(r"(?:tail|head)(?:\s+-[nc]?\s*\d+|\s+-\d+)?\s*$")


def label(result: str, command: str = "") -> str:
    """A stored result in plain words for a person. Display only: what is stored, and what counts as passed, is unchanged.
    A result that is not clear says why when the command itself shows it: its output was sent to a file, so none is in the transcript."""
    if result == "unclear" and sends_output_to_file(command):
        return "output went to a file"
    return LABELS.get(result, result)


def sends_output_to_file(command: str) -> bool:
    """Whether the command writes its standard output to a file (> file, >> file, &> file), so the transcript holds none of it.
    2>&1 and anything to /dev/null do not count, and neither does a redirect of errors alone."""
    for found in REDIRECTION.finditer(command):
        word = found.group(0).strip()
        if not found.group(1) and re.match(r"(?:1?>>?|&>>?)", word) and not re.search(r"&\d+$|/dev/null$", word):
            return True
    return False


def display_command(command: str) -> str:
    """The command as a person reads it: without redirections (2>&1, > file, >> file) and a closing | tail or | head, which only
    shape the output. Display only; the stored command and the pass/fail rules never see this. A command that would come out empty is kept."""
    kept = [(op, REDIRECTION.sub(lambda found: found.group(1) or "", step)) for op, step in split_steps(command)]
    while len(kept) > 1 and kept[-1][0] == "|" and TRIMMED_PIPE.fullmatch(kept[-1][1].strip()):
        kept.pop()
    shown = ""
    for op, step in kept:
        step = step.strip()
        shown += (f" {op.strip() or ';'} " if op and shown else "") + step
    return shown.strip() or command


SENSITIVE = re.compile(r"(?i)token|secret|passw(?:or)?d|api[_-]?key|auth")
SECRET_WORD = re.compile(r"(?i)^(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_\w{8,})$")


def strip_secrets(text: str) -> str:
    """The command with every secret-looking value removed whole. Arguments are read as a shell reads them, so a quoted value with
    spaces goes in one piece. A line a shell cannot read (an open quote) keeps only the words before the first quote."""
    try:
        words = shlex.split(text)
    except ValueError:
        words = text.split()
        quoted = next((at for at, word in enumerate(words) if re.search("[\"']", word)), len(words))
        words = words[:quoted]
    kept, skip = [], False
    for word in words:
        if skip:  # the value after a sensitive flag goes, whatever it looks like
            skip = False
            continue
        if re.search(r"(?i)\b(?:authorization|cookie)\s*:", word):
            continue
        name, equals, value = word.partition("=")
        if SECRET_WORD.match(word) or word.lower() == "bearer":
            skip = word.lower() == "bearer"
            continue
        if SENSITIVE.search(name.lstrip("-")) and (name.startswith("-") or equals):
            skip = not equals and name.startswith("-")
            continue
        kept.append(shlex.quote(word) if re.search(r"\s", word) else word)
    return SECRET.sub("", " ".join(kept))


def split_steps(command: str) -> list[tuple[str, str]]:
    """Split a shell line into (operator before it, step) pieces. An operator or newline inside quotes is text, not a step boundary."""
    pieces, buf, before, quote, at = [], [], "", "", 0
    while at < len(command):
        char = command[at]
        if char == "\\" and quote != "'" and at + 1 < len(command):
            buf.append(command[at:at + 2])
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
    """The command a step really runs: leading settings and wrappers like timeout or nice go, with their own options.
    A wrapper written any way not listed gives an empty step, because a wrong test run is worse than a missing one."""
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
        used = step[:words[at].start()]
        if "\\" in used or used.count("'") % 2 or used.count('"') % 2:
            return ""
        step = step[words[at].start():]
        if words[0][0] == "env":
            step = ENV.sub("", step)


def recognise(command: str, background: bool = False) -> dict | None:
    """Say whether a Bash command runs tests: its stored form (no env, no secrets, 80 characters), the runner, whether the test is
    the only command (a leading cd and a redirect are fine), and whether an `echo ... $?` right after it reports its status."""
    command = HEREDOC.sub(lambda found: f"<<{found[1]}", command)  # a heredoc's body is text, not commands
    pieces = split_steps(command)
    background = background or any(before == "&" for before, _ in pieces)  # a step sent to the background has no result to read
    steps = [(before, unwrap(step.strip())) for before, step in pieces if step.strip()]
    for number, (before, body) in enumerate(steps):
        runner = next((name for name, pattern in RUNNERS if pattern.match(body)), None)
        if not runner:
            continue
        after = steps[number + 1:]
        marker = len(after) == 1 and bool(re.match(r"echo\b.*\$\?", after[0][1])) and after[0][0] in CHAINED
        alone = not background and all(step.startswith("cd ") and sep in CHAINED for sep, step in steps[:number]) and before in CHAINED and (not after or marker)
        shown = " ".join(strip_secrets(body).split())[:COMMAND_WIDTH]
        return {"command": shown, "runner": runner, "alone": alone, "marker": alone and marker}
    return None


def summary(runner: str, text: str) -> str | None:
    """The one clear verdict a runner's own final lines give, or None when they give none or disagree."""
    text = ANSI.sub("", text).replace("\r", "")
    verdicts = set()
    if runner in ("unittest", *GENERIC):
        found = UNITTEST_LINE.findall(text)
        verdicts |= {"passed" if found[-1] == "OK" else "failed"} if found else set()
    if runner in ("pytest", *GENERIC):
        found = PYTEST_LINE.findall(text)
        if found and re.search(r"\d+ (?:failed|errors?)", found[-1]):
            verdicts.add("failed")
        elif found and re.search(r"\d+ passed", found[-1]):
            verdicts.add("passed")
    if runner in ("go", *GENERIC):
        last = {}
        for status, package in GO_PACKAGE.findall(text):
            last[package] = status  # a package run again counts as its last run
        if "FAIL" in last.values() or (not last and GO_FAIL.search(text)):
            verdicts.add("failed")
        elif last:
            verdicts.add("passed")
    if runner in ("cargo", *GENERIC):
        found = CARGO_LINE.findall(text)
        verdicts |= {"failed" if "FAILED" in found else "passed"} if found else set()
    if runner in ("jest", "vitest", *GENERIC):
        found = JEST_LINE.findall(text)
        if found and re.search(r"\d+ failed", found[-1]):
            verdicts.add("failed")
        elif found and re.search(r"\d+ passed", found[-1]):
            verdicts.add("passed")
    if runner in ("rspec", *GENERIC):
        found = RSPEC_LINE.findall(text)
        verdicts |= {"passed" if found[-1] == "0" else "failed"} if found else set()
    if runner in ("mvn", *GENERIC):
        found = MVN_LINE.findall(text)
        verdicts |= {"passed" if found[-1] == "SUCCESS" else "failed"} if found else set()
    return verdicts.pop() if len(verdicts) == 1 else None


def judge(call, is_error: bool | None, text: str) -> str:
    """What a run came to, from the best evidence it has."""
    if call["marker"]:
        found = MARKER.findall(text)
        if found:
            return "passed" if found[-1] == "0" else "failed"
    elif call["alone"]:
        if re.match(r"Exit code [1-9]", text):  # a refused or interrupted call is also an error, but it ran nothing
            return "failed"
        if is_error is False:
            return "passed"
    said = summary(call["runner"], text)
    return f"output says {said}" if said else "unclear"


def keep(db: sqlite3.Connection, session: str, source: str, scan, erased: set[str], ignored: list[str], scope=None) -> None:
    """Inside the caller's transaction: park each new call, then settle every call a result in this scan answers. A call whose
    result is not in yet stays in pending_tests for a later batch. A call that ran outside the scope is neither parked nor settled."""
    erased = erased | parent_events(db)
    for call in scan.calls:
        if call.event_ref in erased or is_ignored(call.cwd, ignored) or is_ignored(call.root, ignored) or is_throwaway(call.cwd):
            continue
        if scope is not None and not scope.allows(call.cwd, call.root):
            continue
        if not db.execute("SELECT 1 FROM test_runs WHERE ref = ?", (call.ref,)).fetchone():
            db.execute("INSERT OR IGNORE INTO pending_tests (ref, session, event_ref, at, command, runner, alone, marker, cwd, root, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (call.ref, session, call.event_ref, call.at, call.command, call.runner, int(call.alone), int(call.marker), call.cwd, call.root, source))
    for found in scan.results:
        row = db.execute("SELECT * FROM pending_tests WHERE ref = ?", (found.ref,)).fetchone()
        if not row:
            continue
        db.execute("DELETE FROM pending_tests WHERE ref = ?", (found.ref,))
        if row["event_ref"] in erased or is_ignored(row["cwd"], ignored) or is_ignored(row["root"], ignored) or is_throwaway(row["cwd"]):
            continue
        if scope is not None and not scope.allows(row["cwd"], row["root"]):
            continue
        verdict = judge({"runner": row["runner"], "alone": row["alone"], "marker": row["marker"]}, found.is_error, found.text)
        project = project_id(row["root"])
        if row["root"]:
            db.execute("INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (row["root"], project))
        db.execute("INSERT OR IGNORE INTO test_runs (project, session, ref, event_ref, at, command, result, source, cwd, root) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (project, row["session"], row["ref"], row["event_ref"], row["at"], row["command"], verdict, row["source"], row["cwd"], row["root"]))


def parent_events(db: sqlite3.Connection, erased: set[str] = frozenset()) -> set[str]:
    """The entries that carry the notes erased: erasing a note erases the runs on its own entry, so a re-read or repair keeps them gone.
    A run recorded on a separate line from the reply or note is not linked to it and stays."""
    return {row[0] for row in db.execute("SELECT DISTINCT event_ref FROM note_rows WHERE ref IN (SELECT ref FROM actions WHERE action = 'erase')")}


def clock(at: str) -> str:
    """A run's time of day, in the reader's own zone."""
    try:
        return datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    except ValueError:
        return "--:--"


def recent(db: sqlite3.Connection, project: str, most: int = SHOWN) -> list[dict]:
    register_scope(db)
    rows = db.execute("SELECT at, result, command FROM test_runs WHERE project = ? AND hidden = 0 AND tabstop_in_scope(cwd) ORDER BY at DESC, id DESC LIMIT ?", (project, most))
    return [{"at": row["at"], "result": row["result"], "command": row["command"]} for row in rows]


def history(db: sqlite3.Connection, project: str) -> list[dict]:
    """Every run a project shows, newest first, with its command as a person reads it."""
    register_scope(db)
    rows = db.execute("SELECT at, result, command FROM test_runs WHERE project = ? AND hidden = 0 AND tabstop_in_scope(cwd) ORDER BY at DESC, id DESC", (project,))
    return [{"at": row["at"], "result": row["result"], "command": row["command"], "shown": display_command(row["command"])} for row in rows]


def has_result(run: dict) -> bool:
    """Whether a run came to passed or failed; an unclear run says nothing about where the tests stand."""
    return run["result"] != "unclear"


def latest_per_command(runs: list[dict]) -> list[dict]:
    """The newest run with a result of each distinct command, newest first. `runs` is newest first."""
    found: dict[str, dict] = {}
    for run in runs:
        if has_result(run) and run["shown"] not in found:
            found[run["shown"]] = run
    return list(found.values())


def headline(runs: list[dict]) -> dict | None:
    """The overview's one test fact: the newest result of the command run most often (the newer one on a tie), or None when it has none."""
    counts: dict[str, int] = {}
    for run in runs:
        counts[run["shown"]] = counts.get(run["shown"], 0) + 1
    if not counts:
        return None
    best = max(counts.values())
    top = next(run["shown"] for run in runs if counts[run["shown"]] == best)
    return next((run for run in runs if run["shown"] == top and has_result(run)), None)


def count(db: sqlite3.Connection, project: str) -> int:
    """How many test runs a project shows in all, of which `recent` returns the newest few."""
    register_scope(db)
    return db.execute("SELECT COUNT(*) FROM test_runs WHERE project = ? AND hidden = 0 AND tabstop_in_scope(cwd)", (project,)).fetchone()[0]


def utc(moment: str) -> str:
    return datetime.fromisoformat(moment).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def day_runs(db: sqlite3.Connection, project: str, begin: str, end: str) -> dict:
    """A project-day's runs as counts and the failed ones. begin and end are the day's window."""
    register_scope(db)
    rows = db.execute("SELECT at, result, command FROM test_runs WHERE project = ? AND hidden = 0 AND tabstop_in_scope(cwd) AND substr(at, 1, 19) >= ? AND substr(at, 1, 19) < ? ORDER BY at, id",
                      (project, utc(begin), utc(end))).fetchall()
    said = [row["result"].replace("output says ", "") for row in rows]
    last: dict[str, str] = {}
    for row in rows:
        last[display_command(row["command"])] = row["result"]
    return {"passed": said.count("passed"), "failed": said.count("failed"), "unclear": said.count("unclear"),
            "ended_failing": [command for command, result in last.items() if result.endswith("failed")],
            "failed_runs": [{"at": row["at"], "result": row["result"], "command": row["command"]} for row in rows if row["result"].endswith("failed")]}


def day_runs_empty() -> dict:
    return {"passed": 0, "failed": 0, "unclear": 0, "ended_failing": [], "failed_runs": []}

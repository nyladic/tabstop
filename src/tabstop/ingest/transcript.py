"""Turn the bytes of a Claude transcript into clean events, without any model."""

import os
import re
import time
import unicodedata
from pathlib import Path

from tabstop.core import jsontext
from tabstop.core.notes import ATTEMPT
from tabstop.core.projects import is_throwaway
from tabstop.core.safeopen import open_regular
from tabstop.core.slim import dataclass, field
from tabstop.ingest import runscan

AUTOMATED_TAGS = (
    "bash-input",
    "bash-stderr",
    "bash-stdout",
    "command-message",
    "command-name",
    "command-args",
    "local-command-caveat",
    "local-command-stderr",
    "local-command-stdout",
    "system-reminder",
    "task-notification",
)
FILE_TOOLS = ("Edit", "Write", "NotebookEdit")
# Another tool may end a reply with a footer; it isn't the conversation and would hide notes.
FOOTER_HEAD = re.compile(r"([^\w\s`#>*|\[(-]{1,2}) [a-z][a-z0-9-]*(?=[ :]|$)(.*)")
FOOTER_KEY = re.compile(r"\s*:?\s*[a-z][a-z_-]*:(?:\s|$)")
FOOTER_KEYED = re.compile(
    r"\s*(?:\u00b7|(?:-\s+)?[a-z][a-z_-]*:(?:\s|$))"
)  # a line that shows this is a tool's record, not someone's sentence
FOOTER_LINE = re.compile(
    r"\s*(?:[a-z][a-z_-]*\b|\u00b7|-\s+[a-z][a-z_-]*:(?:\s|$))"
)  # a word, a dot, or a "- key:" bullet
SYMBOLS = ("So", "Sk", "Cf", "Mn")
UNKNOWN_FORMAT_ENTRIES = 5
UNKNOWN_FORMAT_BYTES = 1_000_000
# More than half of a long transcript's bytes are these lines, and no reader uses one, so they are
# passed by their first bytes, unparsed. Only a file's first timestamp may come from one, and a line
# that names a folder anywhere is parsed, so a folder change is always followed.
REQUEST_LOG = b'{"type":"api-request'
ESCAPED_CWD = re.compile(
    rb"\\u00(?:6[34]|77)", re.IGNORECASE
)  # c, d or w written as \u0063 and so on


@dataclass(frozen=True)
class Event:
    """One thing said, with where it was said.

    ref comes from the entry's own id, so a re-read gives the same ref.
    """

    ref: str
    who: str
    how: str
    text: str
    at: str
    byte: int
    cwd: str
    root: str
    turn: int
    inherited: bool = False  # the folder is the session's last known one, not this line's own


@dataclass(frozen=True)
class Work:
    """One call to a tool that changes a file, with where it ran."""

    ref: str
    turn: int
    cwd: str
    root: str
    at: str
    byte: int
    path: str = ""  # project-relative; "" when unknown or outside the project
    outside: int = 0
    event_ref: str = ""


@dataclass(frozen=True)
class TestCall:
    """One Bash call that runs a test command, waiting for its result."""

    ref: str
    event_ref: str
    at: str
    command: str
    runner: str
    alone: bool
    marker: bool
    cwd: str
    root: str
    byte: int = 0


@dataclass(frozen=True)
class TestResult:
    """What a tool said back to a call: its error flag (None if absent) and its output's end."""

    ref: str
    is_error: bool | None
    text: str


@dataclass
class Scan:
    """What one read found. settled, root and turn are where the next read carries on."""

    events: list[Event] = field(default_factory=list)
    work: list[Work] = field(default_factory=list)
    calls: list[TestCall] = field(default_factory=list)
    results: list[TestResult] = field(default_factory=list)
    unplaced: list[str] = field(default_factory=list)  # test calls whose folder can't be known
    settled: int = 0
    folder: str = ""
    root: str = ""
    here: str = ""
    turn: int = 0
    error: str = ""
    more: bool = False  # stopped at the byte limit, with complete lines still unread
    first_at: str = (
        ""  # the first valid timestamp among the lines this scan read, "" when none had one
    )
    runs: runscan.RunFacts = field(default_factory=runscan.RunFacts)

    def mark(self) -> tuple:
        """What this scan holds now, so a line that cannot be settled can be taken back whole."""
        facts = self.runs
        lists = (self.events, self.work, self.calls, self.results, self.unplaced)
        runs = (facts.edits, facts.spawns, facts.returns, facts.turns)
        dicts = (facts.commits, facts.outcomes, facts.commit_calls)
        scalars = (self.folder, self.root, self.here, self.turn, self.first_at)
        run_scalars = (
            facts.first_at,
            facts.last_at,
            facts.first_ref,
            facts.first_cwd,
            facts.first_root,
        )
        last_turn = list(facts.turns[-1]) if facts.turns else None
        return (
            [len(one) for one in lists + runs],
            [one.position() for one in dicts],
            scalars,
            run_scalars,
            last_turn,
        )

    def rewind(self, mark: tuple) -> None:
        """Take back everything added since `mark`, so a rejected line contributes nothing."""
        facts = self.runs
        sizes, dicts, scalars, run_scalars, last_turn = mark
        lists: tuple[list, ...] = (self.events, self.work, self.calls, self.results, self.unplaced)
        runs: tuple[list, ...] = (facts.edits, facts.spawns, facts.returns, facts.turns)
        for one, size in zip(lists + runs, sizes):
            del one[size:]
        for journal, position in zip((facts.commits, facts.outcomes, facts.commit_calls), dicts):
            journal.rewind(position)
        self.folder, self.root, self.here, self.turn, self.first_at = scalars
        facts.first_at, facts.last_at, facts.first_ref, facts.first_cwd, facts.first_root = (
            run_scalars
        )
        if last_turn is not None:
            facts.turns[-1][:] = last_turn


class OutOfTime(Exception):
    """The caller's deadline passed in the middle of a batch, which is dropped whole."""


@dataclass
class Counts:
    """What a file has shown so far, carried across batches so the format is judged on the whole
    file, once it is all read.
    """

    user_texts: int = 0
    origins: int = 0
    conversation: int = 0
    bytes: int = 0
    from_start: bool | None = None  # whether these counts began at the first byte

    def copy(self) -> "Counts":
        return Counts(self.user_texts, self.origins, self.conversation, self.bytes, self.from_start)


def next_line(file, deadline: float | None) -> bytes:
    """Read one line in chunks, so a huge one cannot hold the caller past its deadline."""
    parts = []
    while True:
        chunk = file.readline(1 << 20)
        parts.append(chunk)
        if not chunk or chunk.endswith(b"\n"):
            return b"".join(parts)
        if deadline is not None and time.monotonic() > deadline:
            raise OutOfTime


def block_text(content: str | list) -> str:
    """Return the text of a message's content, a plain string or a list of blocks."""
    if isinstance(content, str):
        return content.strip()
    parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(parts).strip()


def footer_head(line: str) -> re.Match | None:
    """Find a footer's first line: a symbol and one lowercase word, like a tool signing its work."""
    found = FOOTER_HEAD.fullmatch(line)
    return (
        found if found and all(unicodedata.category(char) in SYMBOLS for char in found[1]) else None
    )


def without_footer(text: str) -> str:
    """Drop a footer ending the reply: a head with a key beside it or lines under it, each opening
    with a lowercase word or a dot. Anything else stays as written: a note below it, capitalised
    text, or an open code fence.
    """
    lines = (
        text.splitlines()
    )  # the same line breaks the note parser sees, or a note could pass as footer text
    at = next((number for number in range(len(lines) - 1, 0, -1) if footer_head(lines[number])), 0)
    if not at:
        return text
    body = [line for line in lines[at + 1 :] if line.strip()]
    fenced = sum(line.lstrip().startswith("```") for line in lines[:at]) % 2
    head = footer_head(lines[at])
    assert head is not None  # `at` is the line the search above stopped at
    signed = any(FOOTER_KEYED.match(line) for line in body) or FOOTER_KEY.match(head[2])
    if (
        fenced
        or not signed
        or any(not FOOTER_LINE.match(line) or ATTEMPT.match(line.strip()) for line in body)
    ):
        return text
    return "".join(text.splitlines(keepends=True)[:at]).rstrip()


def typed_while_working(
    scan: Scan, entry: dict, here: str, line_start: int, own: bool = True
) -> None:
    """Keep a message the person typed while Claude was working.

    It is its own line, so it never moves the turn number. Messages from other sessions (peer) and
    task notices carry another origin kind and are not the person's words. `here` is the folder this
    entry ran in; when the entry carried none (own is False) the event is marked inherited.
    """
    found = entry.get("attachment")
    origin = found.get("origin") if isinstance(found, dict) else None
    if not (
        isinstance(found, dict)
        and found.get("type") == "queued_command"
        and isinstance(origin, dict)
        and origin.get("kind") == "human"
    ):
        return
    text = block_text(found["prompt"]) if isinstance(found.get("prompt"), (str, list)) else ""
    if text and entry.get("uuid") and not is_automated(text):
        scan.events.append(
            Event(
                entry["uuid"],
                "you",
                "typed",
                text,
                entry.get("timestamp", ""),
                line_start,
                here,
                scan.root,
                scan.turn,
                not own,
            )
        )


def is_automated(text: str) -> bool:
    """Tell apart text the tool injects from text the user pasted, by naming the tool's own tags."""
    return any(text.startswith(f"<{tag}") for tag in AUTOMATED_TAGS)


def file_tool_calls(content: str | list) -> list[dict]:
    """A message's calls to tools that change a file."""
    if not isinstance(content, list):
        return []
    return [
        b
        for b in content
        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in FILE_TOOLS
    ]


def edit_path(block: dict, cwd: str, root: str) -> tuple[str, int]:
    """The edited file as a project-relative path, and whether it lies outside the project.

    The boundary is lexical: `..` is resolved but symlinks are not, so a link inside the project
    that points elsewhere still reads as inside. An unusable input gives ("", 0); a path outside
    gives ("", 1), so no path outside the project is ever stored.
    """
    tool_input = block.get("input")
    if not isinstance(tool_input, dict):
        return "", 0
    named = tool_input.get("notebook_path" if block.get("name") == "NotebookEdit" else "file_path")
    if not isinstance(named, str) or not named or not root:
        return "", 0
    found = os.path.normpath(os.path.join(cwd, named))
    inside = os.path.relpath(found, root)
    if inside == ".." or inside.startswith(".." + os.sep) or os.path.isabs(inside):
        return "", 1
    return inside.replace(os.sep, "/"), 0


def test_blocks(
    scan: Scan,
    content,
    uuid: str,
    at: str,
    here: str,
    waiting,
    byte: int = 0,
    output=None,
    locate=None,
) -> None:
    """Keep the test commands a message calls and the results that answer a call waiting for one.

    `output` is the entry's toolUseResult, read only when a result's own content is empty.
    `locate(cwd, root)` files a run that ran in another folder under that folder's project.
    """
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use":
            _test_call(scan, block, uuid, at, here, byte, locate)
        elif block.get("type") == "tool_result" and (
            block.get("tool_use_id") in waiting
            or any(c.ref == block.get("tool_use_id") for c in scan.calls)
        ):
            _test_result(scan, block, output)


def run_place(command: str, here: str, root: str, locate) -> tuple[str, str] | None:
    """The folder and project root a test run belongs to: the folder its test step ran in, mapped
    to a project the way a session's folder is. A folder outside the session's project is never
    filed under the session's start folder. None when the folder can't be known or belongs to no
    project."""
    from tabstop.core import testparse
    from tabstop.core.projects import is_inside

    places = testparse.run_places(command, here)
    if places is None:
        return None
    if places == [here]:
        return here, root
    locate = locate or (lambda cwd, current: (cwd, current or cwd))
    found = set()
    for folder in places:
        real = os.path.realpath(folder)
        found.add(locate(folder, root if root and is_inside(real, root) else ""))
    if len({place[1] for place in found}) != 1:
        return None  # test paths in two projects: the run is no one project's
    if len(places) > 1:
        common = os.path.commonpath(places)
        real = os.path.realpath(common)
        cwd = locate(common, root if root and is_inside(real, root) else "")[0]
        return (cwd, found.pop()[1]) if found else None
    cwd, project_root = found.pop()
    return (cwd, project_root) if project_root else None


def _test_call(
    scan: Scan, block: dict, uuid: str, at: str, here: str, byte: int, locate=None
) -> None:
    if not (
        block.get("name") == "Bash" and isinstance(block.get("input"), dict) and block.get("id")
    ):
        return
    # Loaded by the first Bash call a transcript holds, not at startup.
    from tabstop.core import testparse

    found = testparse.recognise(
        str(block["input"].get("command", "")), bool(block["input"].get("run_in_background"))
    )
    if found:
        place = run_place(str(block["input"].get("command", "")), here, scan.root, locate)
        if place is None:
            scan.unplaced.append(str(block["id"]))
            return
        call = TestCall(
            str(block["id"]),
            uuid,
            at,
            found["command"],
            found["runner"],
            found["alone"],
            found["marker"],
            place[0],
            place[1],
            byte,
        )
        scan.calls.append(call)


def _test_result(scan: Scan, block: dict, output=None) -> None:
    from tabstop.core import testparse as core_testparse

    flag = block.get("is_error")
    content = block.get("content", "")
    text = content if isinstance(content, str) else block_text(content)
    if not text:  # Code Mode's passing inner calls: the output is only on the entry
        text = runscan.command_output(output)
    flag = flag if isinstance(flag, bool) else None
    scan.results.append(TestResult(str(block["tool_use_id"]), flag, text[-core_testparse.TAIL :]))


def valid_timestamp(value) -> str:
    """Return the value when `parse_time` reads it as a timestamp, otherwise ''."""
    if not isinstance(value, str) or not value:
        return ""
    # Imported here: view needs the store, which needs this module.
    from tabstop.core.viewtypes import parse_time

    return value if parse_time(value) is not None else ""


class _Pass:
    """The state of one `scan_claude` call, so each kind of line has its own small method."""

    def __init__(self, scan: Scan, counts: Counts, locate, tests_only: bool, waiting) -> None:
        self.scan = scan
        self.counts = counts
        self.locate = locate
        self.tests_only = tests_only
        self.waiting = waiting
        scan.runs.waiting = waiting  # the ids of calls still waiting for a result
        self.places: dict = {}  # (cwd, root) -> what locate said, for this one batch

    def where(self, cwd: str, root: str) -> tuple[str, str]:
        """What locate says of a folder, once a batch."""
        key = (cwd, root)
        if key not in self.places:
            self.places[key] = self.locate(cwd, root)
        return self.places[key]

    def move(self, entry: dict) -> None:
        """Follow the entry's own folder, never the previous line's. Each folder is resolved once
        a batch: nearly every line repeats the one before it."""
        scan = self.scan
        if entry.get("cwd"):
            key = (entry["cwd"], scan.root)
            if key not in self.places:
                self.places[key] = self.locate(entry["cwd"], scan.root)
            scan.here, scan.root = self.places[key]
            scan.folder = scan.folder or scan.here

    def take(self, entry: dict, line_start: int) -> None:
        """Keep what one parsed line says. Sets scan.error when the line cannot be settled."""
        scan = self.scan
        kind = entry.get("type")
        self.counts.conversation += kind in ("user", "assistant")
        if kind == "attachment":
            self.move(entry)
            if not self.tests_only:  # a subagent's queued messages are its conversation
                typed_while_working(scan, entry, scan.here, line_start, bool(entry.get("cwd")))
            return
        if (entry.get("isSidechain") and not self.tests_only) or entry.get("isCompactSummary"):
            return
        self.move(entry)
        if kind not in ("user", "assistant"):
            return
        message = entry.get("message")
        if self.tests_only:  # a subagent's file: its commands and results only
            if isinstance(message, dict):
                runscan.note(scan.runs, entry, scan, line_start)
                content = message.get("content")
                test_blocks(
                    scan,
                    content,
                    entry.get("uuid", ""),
                    entry.get("timestamp", ""),
                    scan.here,
                    self.waiting,
                    line_start,
                    entry.get("toolUseResult"),
                    self.where,
                )
            return
        if not isinstance(message, dict) or "content" not in message:
            scan.error = f"{kind} entry at byte {line_start} has no message content"
            return
        runscan.note(scan.runs, entry, scan, line_start)
        if kind == "assistant":
            self.reply(entry, message["content"], line_start)
        else:
            self.prompt(entry, message["content"], line_start)

    def event(self, entry: dict, line_start: int, uuid: str, who: str, kind: str, text: str):
        scan = self.scan
        scan.events.append(
            Event(
                uuid,
                who,
                kind,
                text,
                entry.get("timestamp", ""),
                line_start,
                scan.here,
                scan.root,
                scan.turn,
            )
        )

    def reply(self, entry: dict, content, line_start: int) -> None:
        scan = self.scan
        uuid, at = entry.get("uuid", ""), entry.get("timestamp", "")
        test_blocks(scan, content, uuid, at, scan.here, self.waiting, line_start, None, self.where)
        text = without_footer(block_text(content))
        for index, block in enumerate(file_tool_calls(content)):
            path, outside = edit_path(block, scan.here, scan.root)
            scan.work.append(
                Work(
                    f"{uuid}:{index}",
                    scan.turn,
                    scan.here,
                    scan.root,
                    at,
                    line_start,
                    path,
                    outside,
                    uuid,
                )
            )
        if text:
            self.event(entry, line_start, uuid, "ai", "reply", text)

    def prompt(self, entry: dict, content, line_start: int) -> None:
        scan, counts = self.scan, self.counts
        uuid, at = entry.get("uuid", ""), entry.get("timestamp", "")
        test_blocks(
            scan,
            content,
            uuid,
            at,
            scan.here,
            self.waiting,
            line_start,
            entry.get("toolUseResult"),
            self.where,
        )
        text = block_text(content)
        origin = entry.get("turnOrigin")
        result = entry.get("toolUseResult")
        answers = result.get("answers") if isinstance(result, dict) else None
        # A session of only /login or /ide is not an unknown format.
        counts.user_texts += bool(text) and not is_automated(text)
        counts.origins += bool(origin)
        if text and origin and not answers:
            scan.turn += 1
        if answers:
            for index, (question, answer) in enumerate(answers.items()):
                self.event(entry, line_start, f"{uuid}:q{index}", "ai", "asked", question)
                self.event(entry, line_start, f"{uuid}:a{index}", "you", "picked", str(answer))
        elif text and origin == "human" and not is_automated(text):
            self.event(entry, line_start, uuid, "you", "typed", text)
        elif text and origin == "sdk" and not is_automated(text) and not is_throwaway(scan.here):
            self.event(entry, line_start, uuid, "you", "script", text)


def may_name_a_folder(raw: bytes) -> bool:
    """Whether a line could hold a cwd key, written plainly or with any of its letters escaped."""
    return b'"cwd"' in raw or (b"\\u00" in raw and ESCAPED_CWD.search(raw) is not None)


def settle_line(scan: Scan, state: "_Pass", raw: bytes, line_start: int) -> bool:
    """Take one non-blank line into the scan, and say whether the scan may go on."""
    if scan.first_at and raw.startswith(REQUEST_LOG) and not may_name_a_folder(raw):
        return True  # Claude Code's copy of a request: no folder, no message, nothing kept
    try:
        entry = jsontext.loads(raw)
        if not isinstance(entry, dict):
            raise ValueError("not an object")
    except jsontext.TooDeep:
        return True  # valid but too deep to read, so this line holds nothing we can use
    except ValueError:
        scan.error = f"line at byte {line_start} is not valid JSON"
        return False
    mark, counted = scan.mark(), state.counts.copy()
    scan.first_at = scan.first_at or valid_timestamp(entry.get("timestamp"))
    try:
        state.take(entry, line_start)
    except (AttributeError, TypeError, KeyError, IndexError, ValueError):
        scan.error = "unexpected shape"
    if scan.error:  # valid JSON of a shape this reader does not know adds nothing and is passed
        scan.rewind(mark)  # over, so one such line never stops the file for good
        scan.error = ""
        state.counts.__dict__.update(counted.__dict__)
        return True
    for journal in (scan.runs.commits, scan.runs.outcomes, scan.runs.commit_calls):
        journal.settle()
    return True


def reject_unknown_format(scan: Scan, counts: Counts, first: tuple, start: int) -> None:
    """Fail a read from the start that found only text no prompt could be recognised in."""
    rejected = counts.user_texts >= UNKNOWN_FORMAT_ENTRIES or (
        counts.bytes >= UNKNOWN_FORMAT_BYTES and not counts.conversation
    )
    if counts.from_start and not scan.more and not scan.error and not counts.origins and rejected:
        scan.error = "unknown transcript format, as no prompts could be recognised"
        scan.root, scan.turn, scan.here = first
        scan.settled = start
        scan.first_at = ""


def scan_claude(
    path: Path,
    start: int = 0,
    root: str = "",
    turn: int = 0,
    locate=None,
    here: str = "",
    limit: int = 0,
    deadline: float | None = None,
    counts: Counts | None = None,
    stop: int | None = None,
    waiting=frozenset(),
    tests_only: bool = False,
    skip=(),
) -> Scan:
    """Read complete lines from start, once each, and settle where the next read carries on.

    Stops on a line boundary once `limit` bytes (when set) are read, and never past `stop` (a size
    snapshot), so a file that keeps growing cannot hold a sweep. `locate(cwd, root)` gives a line's
    real folder and its project's root; it sees lines in order, skipping side branches, so the
    session's project is the same however many reads it takes. Lines that begin in a stretch of
    `skip` are passed over whole.
    """
    locate = locate or (lambda cwd, current: (cwd, current or cwd))
    first = (root, turn, here)
    scan = Scan(settled=start, root=root, turn=turn, here=here)
    counts = counts or Counts()
    if counts.from_start is None:
        counts.from_start = start == 0
    state = _Pass(scan, counts, locate, tests_only, waiting)
    offset = start
    lines = 0
    with open_regular(path) as file:
        file.seek(start)
        while True:
            if limit and offset - start >= limit and file.peek(1):
                scan.more = True
                break
            lines += 1
            if deadline is not None and lines % 64 == 0 and time.monotonic() > deadline:
                raise OutOfTime
            raw = next_line(file, deadline)
            if not raw.endswith(b"\n") or (stop is not None and offset + len(raw) > stop):
                break
            line_start, offset = offset, offset + len(raw)
            if any(begin <= line_start < end for begin, end in skip):
                counts.origins += 1  # these lines were understood, so the format is known
                scan.settled = offset
                continue
            if raw.strip() and not settle_line(scan, state, raw, line_start):
                return scan
            scan.settled = offset
    counts.bytes = offset
    reject_unknown_format(scan, counts, first, start)
    return scan

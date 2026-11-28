"""Turn the bytes of a Claude transcript into clean events, without any model."""

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from tabstop_legacy.core.notes import ATTEMPT
from tabstop_legacy.core import testruns
from tabstop_legacy.core.projects import is_throwaway

AUTOMATED_TAGS = (
    "bash-input", "bash-stderr", "bash-stdout", "command-message", "command-name", "command-args",
    "local-command-caveat", "local-command-stderr", "local-command-stdout", "system-reminder",
    "task-notification",
)
FILE_TOOLS = ("Edit", "Write", "NotebookEdit")
# Another tool may end a reply with a footer. It isn't the conversation, and it would hide the notes above it.
FOOTER_HEAD = re.compile(r"([^\w\s`#>*|\[(-]{1,2}) [a-z][a-z0-9-]*(?=[ :]|$)(.*)")
FOOTER_KEY = re.compile(r"\s*:?\s*[a-z][a-z_-]*:(?:\s|$)")
FOOTER_KEYED = re.compile(r"\s*(?:\u00b7|(?:-\s+)?[a-z][a-z_-]*:(?:\s|$))")  # a line that shows this is a tool's record, not someone's sentence
FOOTER_LINE = re.compile(r"\s*(?:[a-z][a-z_-]*\b|\u00b7|-\s+[a-z][a-z_-]*:(?:\s|$))")  # a word, a dot, or a "- key:" bullet
SYMBOLS = ("So", "Sk", "Cf", "Mn")
UNKNOWN_FORMAT_ENTRIES = 5
UNKNOWN_FORMAT_BYTES = 1_000_000


@dataclass(frozen=True)
class Event:
    """One thing said, with where it was said. ref comes from the entry's own id, so a re-read gives the same ref."""

    ref: str
    who: str
    how: str
    text: str
    at: str
    byte: int
    cwd: str
    root: str
    turn: int
    inherited: bool = False  # the folder is the session's last known one, not one this line carried, so no project scope authorizes it


@dataclass(frozen=True)
class Work:
    """One call to a tool that changes a file, with where it ran."""

    ref: str
    turn: int
    cwd: str
    root: str
    at: str
    byte: int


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


@dataclass(frozen=True)
class TestResult:
    """What a tool said back to a call: its error flag (None when absent) and the end of its output."""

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
    settled: int = 0
    folder: str = ""
    root: str = ""
    here: str = ""
    turn: int = 0
    error: str = ""
    more: bool = False  # stopped at the byte limit, with complete lines still unread


class OutOfTime(Exception):
    """The caller's deadline passed in the middle of a batch, which is dropped whole."""


@dataclass
class Counts:
    """What a file has shown so far, carried across batches so the format is judged on the whole file, once it is all read."""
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
    """Return the text of a message's content, which is either a plain string or a list of blocks."""
    if isinstance(content, str):
        return content.strip()
    parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(parts).strip()


def footer_head(line: str) -> re.Match | None:
    """Find a footer's first line: a symbol and one lowercase word, like a tool signing its work."""
    found = FOOTER_HEAD.fullmatch(line)
    return found if found and all(unicodedata.category(char) in SYMBOLS for char in found[1]) else None


def without_footer(text: str) -> str:
    """Drop a footer ending the reply: a head with a key beside it or lines under it, each opening with a lowercase word or a dot.
    Anything else stays as written: a note below it, capitalised text, or an open code fence."""
    lines = text.splitlines()  # the same line breaks the note parser sees, or a note could pass as footer text
    at = next((number for number in range(len(lines) - 1, 0, -1) if footer_head(lines[number])), 0)
    if not at:
        return text
    body = [line for line in lines[at + 1:] if line.strip()]
    fenced = sum(line.lstrip().startswith("```") for line in lines[:at]) % 2
    signed = any(FOOTER_KEYED.match(line) for line in body) or FOOTER_KEY.match(footer_head(lines[at])[2])
    if fenced or not signed or any(not FOOTER_LINE.match(line) or ATTEMPT.match(line.strip()) for line in body):
        return text
    return "".join(text.splitlines(keepends=True)[:at]).rstrip()


def typed_while_working(scan: Scan, entry: dict, here: str, line_start: int, own: bool = True) -> None:
    """Keep a message the person typed while Claude was working. It is its own line, so it never moves the turn number.
    Messages from other sessions (peer) and task notices carry another origin kind and are not the person's words.
    `here` is the folder this entry ran in; when the entry carried none (own is False) the event is marked inherited."""
    found = entry.get("attachment")
    origin = found.get("origin") if isinstance(found, dict) else None
    if not (isinstance(found, dict) and found.get("type") == "queued_command" and isinstance(origin, dict) and origin.get("kind") == "human"):
        return
    text = block_text(found["prompt"]) if isinstance(found.get("prompt"), (str, list)) else ""
    if text and entry.get("uuid") and not is_automated(text):
        scan.events.append(Event(entry["uuid"], "you", "typed", text, entry.get("timestamp", ""), line_start, here, scan.root, scan.turn, not own))


def is_automated(text: str) -> bool:
    """Tell apart text the tool injects from text the user pasted, by naming the tool's own tags."""
    return any(text.startswith(f"<{tag}") for tag in AUTOMATED_TAGS)


def file_tool_calls(content: str | list) -> int:
    """Count a message's calls to tools that change a file."""
    if not isinstance(content, list):
        return 0
    return sum(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in FILE_TOOLS for b in content)


def test_blocks(scan: Scan, content, uuid: str, at: str, here: str, waiting) -> None:
    """Keep the test commands a message calls and the results that answer a call waiting for one. Nothing else of the blocks is kept."""
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and block.get("name") == "Bash" and isinstance(block.get("input"), dict) and block.get("id"):
            found = testruns.recognise(str(block["input"].get("command", "")), bool(block["input"].get("run_in_background")))
            if found:
                scan.calls.append(TestCall(str(block["id"]), uuid, at, found["command"], found["runner"], found["alone"], found["marker"], here, scan.root))
        elif block.get("type") == "tool_result" and (block.get("tool_use_id") in waiting or any(c.ref == block.get("tool_use_id") for c in scan.calls)):
            flag = block.get("is_error")
            content = block.get("content", "")
            text = content if isinstance(content, str) else block_text(content)
            scan.results.append(TestResult(str(block["tool_use_id"]), flag if isinstance(flag, bool) else None, text[-testruns.TAIL:]))


def scan_claude(path: Path, start: int = 0, root: str = "", turn: int = 0, locate=None, here: str = "", limit: int = 0,
                deadline: float | None = None, counts: Counts | None = None, stop: int | None = None,
                waiting=frozenset(), tests_only: bool = False) -> Scan:
    """Read complete lines from start, once each, stopping on a line boundary once limit bytes (when set) are read,
    and never past stop (a size snapshot), so a file that keeps growing cannot hold a sweep. Later text never changes what an earlier line said.

    locate(cwd, root) gives a line's real folder and its project's root. It sees lines in order, skipping side
    branches, so the session's project is the same however many reads it takes.
    """
    locate = locate or (lambda cwd, current: (cwd, current or cwd))
    first_root, first_turn, first_here = root, turn, here
    scan = Scan(settled=start, root=root, turn=turn, here=here)
    counts = counts or Counts()
    if counts.from_start is None:
        counts.from_start = start == 0
    offset = start
    lines = 0
    with path.open("rb") as file:
        file.seek(start)
        while True:
            if limit and offset - start >= limit and file.peek(1):
                scan.more = True
                break
            lines += 1
            if deadline is not None and lines % 64 == 0 and time.monotonic() > deadline:
                raise OutOfTime
            raw = next_line(file, deadline)
            if not raw:
                break
            if not raw.endswith(b"\n"):
                break
            if stop is not None and offset + len(raw) > stop:
                break
            line_start, offset = offset, offset + len(raw)
            if not raw.strip():
                scan.settled = offset
                continue
            try:
                entry = json.loads(raw)
                if not isinstance(entry, dict):
                    raise ValueError("not an object")
            except ValueError:
                scan.error = f"line at byte {line_start} is not valid JSON"
                return scan
            kind = entry.get("type")
            counts.conversation += kind in ("user", "assistant")
            if kind == "attachment":
                if entry.get("cwd"):  # its own folder first, never the previous line's
                    here, scan.root = locate(entry["cwd"], scan.root)
                    scan.here = here
                    scan.folder = scan.folder or here
                if not tests_only:  # a subagent's queued messages are its conversation, which is never stored
                    typed_while_working(scan, entry, here, line_start, bool(entry.get("cwd")))
                scan.settled = offset
                continue
            if (entry.get("isSidechain") and not tests_only) or entry.get("isCompactSummary"):
                scan.settled = offset
                continue
            if entry.get("cwd"):
                here, scan.root = locate(entry["cwd"], scan.root)
                scan.here = here
                scan.folder = scan.folder or here
            if tests_only:  # a subagent's file: its commands and results only, never its words, files or turns
                message = entry.get("message")
                if kind in ("user", "assistant") and isinstance(message, dict):
                    test_blocks(scan, message.get("content"), entry.get("uuid", ""), entry.get("timestamp", ""), here, waiting)
                scan.settled = offset
                continue
            if kind not in ("user", "assistant"):
                scan.settled = offset
                continue
            message = entry.get("message")
            if not isinstance(message, dict) or "content" not in message:
                scan.error = f"{kind} entry at byte {line_start} has no message content"
                return scan
            text = block_text(message["content"])
            at = entry.get("timestamp", "")
            uuid = entry.get("uuid", "")
            test_blocks(scan, message["content"], uuid, at, here, waiting)
            if kind == "assistant":
                text = without_footer(text)
                for index in range(file_tool_calls(message["content"])):
                    scan.work.append(Work(f"{uuid}:{index}", scan.turn, here, scan.root, at, line_start))
                if text:
                    scan.events.append(Event(uuid, "ai", "reply", text, at, line_start, here, scan.root, scan.turn))
                scan.settled = offset
                continue

            origin = entry.get("turnOrigin")
            result = entry.get("toolUseResult")
            answers = result.get("answers") if isinstance(result, dict) else None
            counts.user_texts += bool(text) and not is_automated(text)  # a session of only /login or /ide is not an unknown format
            counts.origins += bool(origin)
            if text and origin and not answers:
                scan.turn += 1
            if answers:
                for index, (question, answer) in enumerate(answers.items()):
                    scan.events.append(Event(f"{uuid}:q{index}", "ai", "asked", question, at, line_start, here, scan.root, scan.turn))
                    scan.events.append(Event(f"{uuid}:a{index}", "you", "picked", str(answer), at, line_start, here, scan.root, scan.turn))
            elif text and origin == "human" and not is_automated(text):
                scan.events.append(Event(uuid, "you", "typed", text, at, line_start, here, scan.root, scan.turn))
            elif text and origin == "sdk" and not is_automated(text) and not is_throwaway(here):
                scan.events.append(Event(uuid, "you", "script", text, at, line_start, here, scan.root, scan.turn))
            scan.settled = offset
    counts.bytes = offset
    rejected = (counts.user_texts >= UNKNOWN_FORMAT_ENTRIES or (counts.bytes >= UNKNOWN_FORMAT_BYTES and not counts.conversation))
    if counts.from_start and not scan.more and not scan.error and not counts.origins and rejected:
        scan.error = "unknown transcript format: no prompts could be recognised"
        scan.settled, scan.root, scan.turn, scan.here = start, first_root, first_turn, first_here
    return scan

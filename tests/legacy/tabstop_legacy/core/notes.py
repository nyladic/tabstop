"""Find the note lines an AI wrote at the very end of a reply. Code only, no model."""

import hashlib
import re
from dataclasses import dataclass

NOTE = re.compile(r"^tabstop(?:\[([^\]\s]+)\])? (state|decided|open|done|rule): (.*\S)\s*$")
ATTEMPT = re.compile(r"^tabstop(?:\[[^\]\s]*\])? (?:state|decided|open|done|rule)\b")
WAS = re.compile(r"^(.*\S),\s*was:\s*(\S.*?)\s*$")
DONE_TARGET = re.compile(r"^([sdorx][0-9a-f]+)[.!?]*(?:(?:[,:]|(?<=[.!?])\s)\s*(.*))?$")
SENTENCE_END = ".!?"
STATE_TARGET = re.compile(r"s[0-9a-f]{8}")
LETTER = {"state": "s", "decided": "d", "open": "o", "rule": "r", "done": "x"}
FENCE = "```"


@dataclass(frozen=True)
class Note:
    """One parsed line. project is empty when the note belongs to the folder's own project."""

    ref: str
    project: str
    type: str
    text: str
    target: str
    position: int = 0


@dataclass(frozen=True)
class Problem:
    """A line that looked like a note but could not count."""

    kind: str
    detail: str


def note_ref(note_type: str, event_ref: str, index: int) -> str:
    """Make an ID from where the note came from, so it never depends on the order sessions are read."""
    digest = hashlib.sha1(f"{event_ref}\0{index}".encode()).hexdigest()
    return LETTER[note_type] + digest[:8]


def parse_line(line: str, event_ref: str, index: int) -> Note | None:
    """Parse one line, or return None when it breaks the format."""
    match = NOTE.match(line)
    if not match:
        return None
    project, note_type, text = match.groups()
    target = ""
    if note_type in ("decided", "rule", "open"):
        replaced = WAS.match(text)
        if replaced:
            text, target = replaced.group(1), replaced.group(2).rstrip(SENTENCE_END)
    elif note_type == "state":
        replaced = WAS.match(text)
        if replaced and STATE_TARGET.fullmatch(replaced.group(2).rstrip(SENTENCE_END)):
            text, target = replaced.group(1), replaced.group(2).rstrip(SENTENCE_END)
    elif note_type == "done":
        closed = DONE_TARGET.match(text)
        if closed:
            target, text = closed.group(1), closed.group(2) or ""
    return Note(note_ref(note_type, event_ref, index), (project or "").lower(), note_type, text, target, index)


def block_start(lines: list[str], attempt: re.Pattern) -> int:
    """Find where the run of note-like lines ending the reply begins."""
    first = len(lines)
    while first > 0 and attempt.match(lines[first - 1]):
        first -= 1
    return first


def parse_reply(text: str, event_ref: str) -> tuple[list[Note], list[Problem]]:
    """Return the notes in a reply's final block, and problems for lines that could not count."""
    lines = text.rstrip().splitlines()
    first = block_start(lines, ATTEMPT)
    above = lines[:first]
    if sum(line.lstrip().startswith(FENCE) for line in above) % 2:
        return [], []

    notes, problems = [], []
    for index, line in enumerate(lines[first:]):
        note = parse_line(line, event_ref, index)
        if note:
            notes.append(note)
        else:
            problems.append(Problem("bad-line", line[:120]))

    fenced = False
    for line in above:
        if line.lstrip().startswith(FENCE):
            fenced = not fenced
        elif not fenced and NOTE.match(line):
            problems.append(Problem("not-at-end", line[:120]))
    return notes, problems

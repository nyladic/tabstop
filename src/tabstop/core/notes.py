"""Find the note lines an AI wrote at the very end of a reply. Code only, no model."""

import hashlib
import re

from tabstop.core.clip import STORED_CHARS, stored
from tabstop.core.slim import dataclass

TAGS = "state|stopped|now|decided|open|todo|ask|idea|done|dropped|rule"
ALIASES = r"[^\s\[\],]+(?:,[^\s\[\],]+)*"
NOTE = re.compile(rf"^tabstop(?:\[({ALIASES})\])? ({TAGS})(?: \[({ALIASES})\])?: (.*\S)\s*$")
RETIRED_LINE = re.compile(r"^tabstop(?:\[.*?\])? (?:todo|ask|idea|done|dropped|open)\b")
ATTEMPT = re.compile(rf"^tabstop(?: (?:{TAGS})\b|\[.*?\]?\s+(?:{TAGS})\b)")
# Looser recognition is only for reporting malformed attempts, never for routing their tags.
LINE = "tabstop {}: {}"  # a note line, as a session writes it
RECOVER = re.compile(rf"^tabstop(?:\[.*?\]? )? ?({TAGS})\b[^:]*: (.*\S)\s*$")
# The retired tags (todo, ask, idea, done, dropped, open) are still read and stored, so an old store
# or transcript parses as it did, and no screen lists them. now and stopped mean the same and are
# stored as state.
SPELLINGS = {"stopped": "state", "now": "state", "todo": "open", "ask": "open", "idea": "open"}
SPELLINGS["dropped"] = "done"
WAS = re.compile(r"^(.*\S),\s*was:\s*(\S.*?)\s*$")
DONE_TARGET = re.compile(r"^([sdorxqi][0-9a-f]+)[.!?]*(?:(?:[,:]|(?<=[.!?])\s)\s*(.*))?$")
SENTENCE_END = ".!?"
STATE_TARGET = re.compile(r"s[0-9a-f]{8,14}")
# A note ID is a letter and 14 hex of the sha1 (56 bits). IDs made before schema 16 had 8 hex;
# each is the start of the wide ID of the same note, so it still names that note
# (docs/dev/wide-note-ref.md).
REF_HEX = 14
LEGACY_HEX = 8
NOTE_ID = re.compile(rf"[sdorxqiw][0-9a-f]{{{LEGACY_HEX},{REF_HEX}}}")
LEGACY_LENGTH = LEGACY_HEX + 1
LETTER = {"state": "s", "decided": "d", "open": "o", "rule": "r", "done": "x"}
# The first letter of an ID is set from the tag the AI wrote. The letters are not hex digits, so an
# ID never reads as a commit. An ID made for a retired tag keeps its old letter.
KIND_LETTERS = {"ask": "q", "idea": "i", "dropped": "w"}


FENCE = "```"


@dataclass(frozen=True)
class Note:
    """One parsed line. project holds explicit names, or is empty for evidence and fallback."""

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


def note_ref(note_type: str, event_ref: str, index: int, written: str = "") -> str:
    """Make an ID from where the note came from, not from the order sessions are read."""
    digest = hashlib.sha1(f"{event_ref}\0{index}".encode()).hexdigest()
    return (KIND_LETTERS.get(written) or LETTER[note_type]) + digest[:REF_HEX]


def parse_line(line: str, event_ref: str, index: int) -> Note | None:
    """Parse one line, or return None when it breaks the format."""
    match = NOTE.match(line)
    if not match:
        return None
    before, written, after, text = match.groups()
    if before is not None and after is not None:
        return None
    project = before if before is not None else after
    note_type = SPELLINGS.get(written, written)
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
    return Note(
        note_ref(note_type, event_ref, index, written),
        project or "",
        note_type,
        stored(text),
        target,
        index,
    )


def block_start(lines: list[str], attempt: re.Pattern) -> int:
    """Find where the run of note-like lines ending the reply begins."""
    first = len(lines)
    while first > 0 and attempt.match(lines[first - 1]):
        first -= 1
    return first


DETAIL_MAX = STORED_CHARS


def cut(line: str) -> str:
    """A problem's line, kept whole up to 2,000 characters; a longer one ends with "…" within them,
    so a stored line says by itself that it was cut."""
    return stored(line, DETAIL_MAX)


def parse_reply(
    text: str, event_ref: str, *, retain_malformed: bool = False
) -> tuple[list[Note], list[Problem]]:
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
        elif any(bracket in line.partition(":")[0] for bracket in "[]"):
            problems.append(Problem("tag-malformed", cut(line)))
            if retain_malformed and (found := RECOVER.match(line)):
                # Retain an identifiable note as unresolved, without accepting a malformed tag.
                # The parser's public result still contains only syntactically valid notes.
                written, body = found.groups()
                recovered = parse_line(LINE.format(written, body), event_ref, index)
                if recovered is not None:
                    from tabstop.core.slim import replace

                    notes.append(replace(recovered, project="["))
        elif not RETIRED_LINE.match(line):  # a retired tag is stored, never asked for again
            problems.append(Problem("bad-line", cut(line)))

    fenced = False
    for line in above:
        if line.lstrip().startswith(FENCE):
            fenced = not fenced
        elif not fenced and NOTE.match(line) and not RETIRED_LINE.match(line):
            problems.append(Problem("not-at-end", cut(line)))
    return notes, problems

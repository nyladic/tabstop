"""What one transcript line says about a run: its edit calls, commits, spawns and results.

Only ids, paths and numbers are kept. A brief, a prompt, a report or a tool's output is never held.
"""

import os
import re
import shlex
from functools import lru_cache

from tabstop.core.clip import STORED_CHARS, stored
from tabstop.core.slim import dataclass, field

FILE_TOOLS = ("Edit", "Write", "NotebookEdit")
SPAWN_TOOLS = ("Agent", "Task")
SEGMENTS = re.compile(r"&&|\|\||[;\n|]")
COMMITTED = re.compile(r"\[[^\]\n]+ ([0-9a-f]{7,40})\]")
TASK_CHARS = STORED_CHARS
UNQUOTED = str.maketrans("", "", "'\"\\")


@dataclass(frozen=True)
class EditCall:
    call_id: str
    event_ref: str
    at: str
    byte: int
    cwd: str
    path: str
    outside: int


@dataclass(frozen=True)
class Spawn:
    id: str
    event_ref: str
    at: str
    task: str
    type: str


@dataclass(frozen=True)
class SpawnResult:
    id: str
    at: str
    agent: str
    type: str
    status: str
    is_error: bool
    duration_ms: int | None
    tokens: int | None


class Journal(dict):
    """A dict that notes each key a write changes and what it held before, so a rejected line can
    be taken back by undoing only its own writes, whatever the dict's size. Every method that
    changes the dict is noted, setdefault, update, pop, popitem, del, |= and clear included."""

    _MISSING = object()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.undo: list = []

    def _note(self, key) -> None:
        self.undo.append((key, super().get(key, self._MISSING)))

    def __setitem__(self, key, value):
        self._note(key)
        super().__setitem__(key, value)

    def __delitem__(self, key):
        self._note(key)
        super().__delitem__(key)

    def setdefault(self, key, default=None):
        if key not in self:
            self._note(key)
        return super().setdefault(key, default)

    def update(self, *args, **kwargs):
        items = dict(*args, **kwargs)  # read once, since an iterator of pairs runs out
        for key in items:
            self._note(key)
        super().update(items)

    def __ior__(self, other):  # type: ignore[misc]
        self.update(other)
        return self

    def pop(self, key, *default):
        if key in self:
            self._note(key)
        return super().pop(key, *default)

    def popitem(self):
        if not self:
            raise KeyError("popitem from an empty journal")  # a KeyError, as dict raises
        key = next(reversed(self))
        self._note(key)
        return super().popitem()

    def clear(self):
        for key in list(self):
            self._note(key)
        super().clear()

    def position(self) -> int:
        return len(self.undo)

    def rewind(self, position: int) -> None:
        """Undo every write made after `position`, newest first."""
        while len(self.undo) > position:
            key, old = self.undo.pop()
            if old is self._MISSING:
                super().pop(key, None)
            else:
                super().__setitem__(key, old)

    def settle(self) -> None:
        """Forget the notes, since what was written is kept."""
        self.undo.clear()


@dataclass
class RunFacts:
    """Everything a scan found for agent runs, in file order."""

    first_at: str = ""
    last_at: str = ""
    first_ref: str = ""
    first_cwd: str = ""
    first_root: str = ""
    edits: list = field(default_factory=list)
    commits: Journal = field(default_factory=Journal)
    spawns: list = field(default_factory=list)
    returns: list = field(default_factory=list)
    outcomes: Journal = field(default_factory=Journal)
    commit_calls: Journal = field(default_factory=Journal)
    waiting: frozenset = frozenset()
    turns: list = field(default_factory=list)  # [opened by a prompt, first time, last time]

    def refs(self) -> set[str]:
        """Every entry the user could erase one of these facts by."""
        found = {edit.event_ref for edit in self.edits}
        found.update(ref for ref, _ in self.commit_calls.values())
        found.update(spawn.event_ref for spawn in self.spawns)
        return found


@lru_cache(maxsize=256)
def top_of(folder: str) -> str:
    """The folder of the worktree a folder is in: the nearest one holding a .git entry."""
    path = folder
    while path and path != os.path.dirname(path):
        if os.path.lexists(os.path.join(path, ".git")):
            return path
        path = os.path.dirname(path)
    return ""


def is_commit(command: str) -> bool:
    """Whether a shell command holds a `git commit` word sequence, with git's own options before
    the verb (-C dir, -c key=value)."""
    for segment in SEGMENTS.split(command):
        bare = segment.translate(UNQUOTED)
        if "git" not in bare or "commit" not in bare:
            continue  # shlex only drops quotes and backslashes, so these words cannot appear
        try:
            words = shlex.split(segment)
        except ValueError:
            continue
        if words[:1] == ["git"] and _verb(words[1:]) == "commit":
            return True
    return False


def _verb(words: list[str]) -> str:
    found = 0
    while found < len(words) and words[found].startswith("-"):
        found += 2 if words[found] in ("-C", "-c") else 1
    return words[found] if found < len(words) else ""


def _text(content) -> str:
    if isinstance(content, str):
        return content
    parts = [b.get("text", "") for b in content or [] if isinstance(b, dict)]
    return "\n".join(p for p in parts if isinstance(p, str))


def command_output(output) -> str:
    """What a Bash call printed, from the entry's toolUseResult: stdout then stderr.

    Claude Code's Code Mode writes a passing inner call's result with empty content, and the output
    only here.
    """
    if not isinstance(output, dict):
        return ""
    parts = [output.get(name) for name in ("stdout", "stderr")]
    return "\n".join(part for part in parts if isinstance(part, str) and part)


def _number(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def note(facts: RunFacts, entry: dict, scan, line_start: int) -> None:
    """Add what one user or assistant line says. `scan` has already followed the line's folder."""
    at = entry.get("timestamp")
    if isinstance(at, str) and len(at) >= 19 and at[:4].isdigit():
        facts.first_at = facts.first_at or at
        facts.last_at = max(facts.last_at, at)
        _turn(facts, entry, at)
    uuid = entry.get("uuid")
    if not isinstance(uuid, str):
        uuid = ""
    facts.first_ref = facts.first_ref or uuid
    if scan.here and not facts.first_cwd:
        facts.first_cwd, facts.first_root = scan.here, scan.root
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return
    for block in content:
        if isinstance(block, dict):
            _block(facts, block, entry, uuid, scan, line_start)


def is_prompt(entry: dict) -> bool:
    """Whether a line is a message to the agent, which starts a turn: a user entry that holds text
    and no tool result. A brief, a resume and a message delivered while it works all are. A user
    entry with no text in it (an image alone, an empty text block, a block of another kind) is
    not, so it carries on the turn it arrives in."""
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if entry.get("type") != "user":
        return False
    if isinstance(content, str):
        return bool(content.strip())
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    return not any(b.get("type") == "tool_result" for b in blocks) and any(
        b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"].strip()
        for b in blocks
    )


def _turn(facts: RunFacts, entry: dict, at: str) -> None:
    """A prompt opens a turn and every later line extends it. Lines before the batch's first prompt
    carry on the turn an earlier batch left open, or open the first one when none is."""
    if is_prompt(entry):
        facts.turns.append([True, at, at])
    elif facts.turns:
        facts.turns[-1][2] = max(facts.turns[-1][2], at)
    else:
        facts.turns.append([False, at, at])


def _block(facts: RunFacts, block: dict, entry: dict, uuid: str, scan, byte: int) -> None:
    at = entry.get("timestamp", "")
    kind = block.get("type")
    if kind == "tool_use":
        _call(facts, block, uuid, at, scan, byte)
    elif kind == "tool_result" and isinstance(block.get("tool_use_id"), str):
        found = block["tool_use_id"]
        facts.outcomes[found] = block.get("is_error") is True
        if (found in facts.commit_calls or found in facts.waiting) and block.get(
            "is_error"
        ) is not True:
            shown = _text(block.get("content")) or command_output(entry.get("toolUseResult"))
            sha = COMMITTED.search(shown)
            if sha:
                facts.commits[found] = sha[1]
        _returned(facts, block, entry, at)


def _call(facts: RunFacts, block: dict, uuid: str, at: str, scan, byte: int) -> None:
    name, found, use = block.get("name"), block.get("id"), block.get("input")
    if not isinstance(found, str) or not isinstance(use, dict):
        return
    if name in FILE_TOOLS:
        from tabstop.ingest.transcript import edit_path

        path, outside = edit_path(block, scan.here, top_of(scan.here) or scan.root)
        facts.edits.append(EditCall(found, uuid, at, byte, scan.here, path, outside))
    elif name == "Bash" and is_commit(str(use.get("command", ""))):
        facts.commit_calls[found] = (uuid, at)
    elif name in SPAWN_TOOLS:
        task = use.get("description")
        if not isinstance(task, str):
            task = ""
        kind = use.get("subagent_type")
        if not isinstance(kind, str):
            kind = ""
        facts.spawns.append(
            Spawn(found, uuid, at, stored(" ".join(task.split()), TASK_CHARS), kind)
        )


def _returned(facts: RunFacts, block: dict, entry: dict, at: str) -> None:
    found = entry.get("toolUseResult")
    if not (isinstance(found, dict) and isinstance(found.get("agentId"), str)):
        return
    status, kind = found.get("status"), found.get("agentType")
    facts.returns.append(
        SpawnResult(
            block["tool_use_id"],
            at,
            found["agentId"],
            kind if isinstance(kind, str) else "",
            status if isinstance(status, str) else "",
            block.get("is_error") is True,
            _number(found.get("totalDurationMs")),
            _number(found.get("totalTokens")),
        )
    )

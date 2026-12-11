"""Turn boundaries and mechanical evidence from admitted source bytes.

Pending content stays in the original transcript. The persisted cursor stops before that turn,
so another reader can pair its calls and results without a durable copy of private inputs.
"""

import hashlib
import time

from tabstop.core import jsontext
from tabstop.core.slim import dataclass, field
from tabstop.ingest import codextools, evidence_commands, transcript


@dataclass
class Operand:
    event: str
    index: int
    kind: str
    path: str
    call: str = ""
    command: bool = False

    def key(self, source: str) -> str:
        return hashlib.sha1(f"{self.event}\0{self.index}\0{source}".encode()).hexdigest()


@dataclass
class Turn:
    byte: int
    end: int = 0
    operands: list[Operand] = field(default_factory=list)
    outcomes: dict[str, bool] = field(default_factory=dict)
    uncertain: int = 0
    complete: bool = False
    private: bool = False
    open: bool = False  # more of it may still be written
    at: str = ""  # when its prompt was typed
    # where each of its lines is, by the line's own ID, kept only while a folder is ignored
    lines: dict[str, int] = field(default_factory=dict)

    def claude(self, entry: dict) -> None:
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return
        index = 0
        for block in content:
            if not isinstance(block, dict):
                continue
            call = block.get("id")
            if block.get("type") == "tool_result" and entry.get("type") == "user":
                ref, flag = block.get("tool_use_id"), block.get("is_error")
                if isinstance(ref, str) and isinstance(flag, bool):
                    self.outcomes[ref] = self.outcomes.get(ref, False) or not flag
            elif (
                block.get("type") == "tool_use"
                and entry.get("type") == "assistant"
                and isinstance(call, str)
                and call
            ):
                index = self.claude_call(entry, block, index)

    def claude_call(self, entry: dict, block: dict, index: int) -> int:
        inputs = block.get("input")
        if not isinstance(inputs, dict):
            return index
        event = entry.get("uuid")
        if not isinstance(event, str) or not event:
            return index
        tool, call = block.get("name"), block["id"]
        cwd = entry.get("cwd")
        cwd = cwd if isinstance(cwd, str) else ""
        if tool == "Bash":
            paths, uncertain = evidence_commands.parse(inputs.get("command"), cwd)
            self.uncertain += uncertain
        elif tool in ("Read", "Edit", "Write", "NotebookEdit"):
            path = evidence_commands.absolute(
                inputs.get("notebook_path" if tool == "NotebookEdit" else "file_path"), cwd
            )
            paths = [("read" if tool == "Read" else "attempted_change", path)] if path else []
        else:
            paths = []
        for kind, path in paths:
            self.operands.append(Operand(event, index, kind, path, call, tool == "Bash"))
            index += 1
        return index

    def codex(self, entry: dict) -> None:
        payload = entry.get("payload")
        if entry.get("type") != "event_msg" or not isinstance(payload, dict):
            return
        kind = payload.get("type")
        if kind == "task_complete":
            self.complete = True
            return
        if kind == "item_completed":
            payload = payload.get("item")
            if not isinstance(payload, dict):
                return
            kind = payload.get("type")
        event = payload.get("call_id", payload.get("id"))
        if not isinstance(event, str) or not event:
            return
        if kind in ("patch_apply_end", "FileChange"):
            self.patch(event, payload, kind == "FileChange")
        elif kind in ("exec_command_end", "CommandExecution"):
            self.command(event, payload)

    def patch(self, event: str, payload: dict, item: bool) -> None:
        changes = payload.get("changes")
        if not isinstance(changes, dict):
            return
        success = (
            payload.get("status") == "completed"
            if item
            else (payload.get("success") is True and payload.get("status") in (None, "completed"))
        )
        kind = "successful_change" if success else "attempted_change"
        for index, (path, change) in enumerate(sorted(changes.items())):
            if isinstance(change, dict) and change.get("type") in codextools.CHANGES:
                absolute = evidence_commands.absolute(path, "")
                if absolute:
                    self.operands.append(Operand(event, index, kind, absolute))

    def command(self, event: str, payload: dict) -> None:
        if (
            codextools.exit_code(payload.get("exit_code")) != 0
            or payload.get("status") not in (None, "completed")
            or payload.get("source", "agent") not in codextools.AGENT_SOURCES
        ):
            return
        cwd = codextools.folder_of(payload.get("cwd"))
        paths = [("command_cwd", cwd)] if cwd else []
        argv = payload.get("command")
        if (
            isinstance(argv, list)
            and len(argv) == 3
            and (argv[:2] == ["bash", "-lc"] or argv[:2] == ["sh", "-c"])
        ):
            operands, uncertain = evidence_commands.parse(argv[2], cwd)
            paths.extend(operands)
            self.uncertain += uncertain
        for index, (kind, path) in enumerate(paths):
            self.operands.append(Operand(event, index, kind, path))


@dataclass
class Batch:
    end: int
    turns: list[Turn] = field(default_factory=list)
    more: bool = False
    start_folder: str = ""
    unresolved: int = 0
    loose: list[tuple[int, int]] = field(default_factory=list)  # private lines before any prompt
    loose_lines: dict[str, int] = field(default_factory=dict)  # and where each is, by its ID

    def private_lines(self) -> dict[str, int]:
        found = dict(self.loose_lines)
        for turn in self.turns:
            if turn.private:
                found.update(turn.lines)
        return found

    def private(self) -> list[tuple[int, int]]:
        """The stretches of the transcript nothing may be kept from."""
        return self.loose + [(turn.byte, turn.end) for turn in self.turns if turn.private]


def prompt(entry: dict, source: str) -> bool:
    if source == "codex":
        from tabstop.ingest import codex

        found = codex.message_of(entry.get("type"), entry.get("payload"))
        return bool(
            found
            and found[1] == "user"
            and found[3]
            and not transcript.is_automated(found[3])
            and not found[3].startswith(codex.INJECTED)
        )
    message = entry.get("message")
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    try:
        text = transcript.block_text(content) if isinstance(content, (str, list)) else ""
    except (TypeError, AttributeError):
        return False
    result = entry.get("toolUseResult")
    answers = result.get("answers") if isinstance(result, dict) else None
    return bool(
        entry.get("type") == "user"
        and entry.get("turnOrigin")
        and text
        and not answers
        and not transcript.is_automated(text)
    )


def scan(
    file,
    source: str,
    start: int,
    upto: int,
    *,
    previous: int | None = None,
    ended: bool = False,
    complete: bool = False,
    limit: int = 0,
    deadline: float | None = None,
    watch=None,
) -> Batch:
    """Read the turns up to `upto`. The last one may still be under way.

    Revisit the last settled turn to include late results after a completion signal. Its already
    recorded identity and successful outcomes remain authoritative in the store.

    With `watch`, the ignored folders, only turns that have ended are read, and one whose records
    name an ignored folder or whose tools reach one is marked private.
    """
    batch = Batch(start)
    turn = None
    offset = min(start, previous) if previous is not None else start
    for position, end, entry, whole in entries(file, offset, upto, source, deadline):
        offset = position
        named = watch is not None and watch.mentions(whole)
        cwd = entry.get("cwd")
        if isinstance(cwd, str) and cwd:
            batch.start_folder = batch.start_folder or cwd
        if prompt(entry, source):
            if turn is not None:
                batch.turns.append(closed(turn, offset, watch))
                batch.end = offset
                if limit and offset - start >= limit:
                    batch.more = True
                    return batch
            said = entry.get("timestamp")
            turn = Turn(
                offset,
                complete=ended and offset == previous,
                at=said if isinstance(said, str) else "",
            )
        if turn is not None:
            turn.private |= named
            keep_line(turn.lines, entry, position, watch)
            if source == "claude":
                turn.claude(entry)
            else:
                turn.codex(entry)
        else:
            batch.end = end  # metadata before the first qualifying prompt
            if named:
                batch.loose.append((position, end))
                keep_line(batch.loose_lines, entry, position, watch)
        offset = end
    if turn is not None:
        turn.open = not (complete or turn.complete)
        # with a folder ignored, a turn that may still come to name it stays out until it ends
        if watch is None or not turn.open:
            batch.turns.append(closed(turn, offset, watch))
            batch.end = offset
    return batch


def keep_line(lines: dict[str, int], entry: dict, position: int, watch) -> None:
    ident = entry.get("uuid")
    if watch is not None and isinstance(ident, str) and ident:
        lines.setdefault(ident, position)


def closed(turn: Turn, end: int, watch) -> Turn:
    turn.end = end
    if watch is not None and not turn.private:
        turn.private = any(watch.covers(operand.path) for operand in turn.operands)
    if not turn.private:
        turn.lines.clear()
    return turn


def entries(file, offset: int, upto: int, source: str, deadline):
    """Yield complete object records, keeping Codex's existing record size cap. The last value is
    all a line holds, even one the reader skips, and the raw line when it cannot be read as JSON."""
    file.seek(offset)
    while offset < upto:
        if deadline is not None and time.monotonic() > deadline:
            raise transcript.OutOfTime
        if source == "codex":
            from tabstop.ingest import codex

            kind, raw, end = codex.read_line(file, offset, upto, codex.CAP, deadline)
            if kind in ("pending", "draining"):
                break
        else:
            raw = transcript.next_line(file, deadline)
            end = offset + len(raw)
            if not raw.endswith(b"\n") or end > upto:
                break
        try:
            entry = whole = jsontext.loads(raw)
        except ValueError:
            entry, whole = {}, raw.decode("utf-8", "replace").replace("\\/", "/")
        if not isinstance(entry, dict) or (
            source == "claude" and (entry.get("isSidechain") or entry.get("isCompactSummary"))
        ):
            entry = {}
        yield offset, end, entry, whole
        offset = end

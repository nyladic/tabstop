"""Write fake Claude transcripts in the real format, so every rule can be tested with known
answers."""

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tabstop.store import connection, migrations, scope

# A new store reads nothing until the user installs. Most tests are about what is read, so they
# start from a store that reads
# everything; the tests about scope set this to False (or never call seed) to get the real default.
READ_EVERYTHING = True
_real_upgrade_8 = migrations.upgrade_8


def _upgrade_8(db, fresh=False):
    _real_upgrade_8(db, fresh)
    if fresh and READ_EVERYTHING:
        scope.add_scope(db, None)


migrations.upgrade_8 = _upgrade_8


def seed(path) -> None:
    """Create a store at a path the way a test's subprocess will find it, reading everything."""
    connection.connect(Path(path)).close()


START = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)


class FakeSession:
    """One fake session file. Each call appends one line, with predictable IDs and times."""

    def __init__(
        self,
        root: Path,
        session: str,
        cwd: str = "/work/alpha",
        folder: str = "proj",
        at: datetime = START,
        step: timedelta = timedelta(minutes=1),
    ):
        self.path = root / folder / f"{session}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.session = session
        self.cwd = cwd
        self.at = at
        self.step = step
        self.count = 0

    def _append(self, entry: dict, uuid: str | None = None) -> str:
        """Add the fields every real entry carries and write the line."""
        self.count += 1
        self.at += self.step
        uuid = uuid or f"{self.session}-{self.count}"
        full = {
            "uuid": uuid,
            "cwd": self.cwd,
            "timestamp": self.at.isoformat().replace("+00:00", "Z"),
            **entry,
        }
        with self.path.open("a") as file:
            file.write(json.dumps(full) + "\n")
        return uuid

    def typed(
        self, text: str, origin: str | None = "human", uuid: str | None = None, **extra
    ) -> str:
        """Add a user message. The origin says who really sent it."""
        entry = {"type": "user", "message": {"role": "user", "content": text}, **extra}
        if origin:
            entry["turnOrigin"] = origin
        return self._append(entry, uuid)

    def queued(self, prompt, kind: str = "human", uuid: str | None = None) -> str:
        """Add a message typed while Claude was working, as an attachment line."""
        found = {
            "type": "queued_command",
            "prompt": prompt,
            "origin": {"kind": kind},
            "commandMode": "prompt",
            "delivery_id": f"d-{self.count}",
            "source_uuid": f"src-{self.count}",
            "runId": "r",
        }
        return self._append({"type": "attachment", "attachment": found}, uuid)

    def ai(self, text: str, uuid: str | None = None, **extra) -> str:
        """Add one AI text entry, which may or may not end up as the turn's final reply."""
        content = [{"type": "text", "text": text}]
        return self._append(
            {"type": "assistant", "message": {"role": "assistant", "content": content}, **extra},
            uuid,
        )

    def tool(self, command: str = "ls") -> str:
        """Add an AI tool call and its result, neither of which is conversation."""
        call = {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": command}}
        self._append({"type": "assistant", "message": {"role": "assistant", "content": [call]}})
        result = {"type": "tool_result", "tool_use_id": "t", "content": "secret tool output"}
        return self._append({"type": "user", "message": {"role": "user", "content": [result]}})

    def tool_edit(self, name: str = "Edit", path: str = "x") -> str:
        """Add an AI call to a tool that changes a file, and its result."""
        key = "notebook_path" if name == "NotebookEdit" else "file_path"
        call = {"type": "tool_use", "id": f"e{self.count}", "name": name, "input": {key: path}}
        self._append({"type": "assistant", "message": {"role": "assistant", "content": [call]}})
        result = {"type": "tool_result", "tool_use_id": call["id"], "content": "edited"}
        return self._append({"type": "user", "message": {"role": "user", "content": [result]}})

    def pick(self, answers: dict[str, str]) -> str:
        """Add the user's answers to a question the AI asked."""
        result = {"type": "tool_result", "tool_use_id": "q", "content": "answered"}
        return self._append(
            {
                "type": "user",
                "message": {"role": "user", "content": [result]},
                "toolUseResult": {"answers": answers},
            }
        )

    def meta(self, kind: str = "ai-title") -> str:
        """Add an entry of a type that is not conversation."""
        return self._append({"type": kind, "aiTitle": "a title"})

    def raw(self, data: bytes) -> None:
        """Append exact bytes, for broken or half-written lines."""
        with self.path.open("ab") as file:
            file.write(data)


class FakeSubagent(FakeSession):
    """One subagent file under its parent session, with the fields Claude Code writes on every line
    of a sidechain. `meta_file` writes the `.meta.json` beside it."""

    def __init__(
        self,
        root: Path,
        session: str,
        agent: str,
        cwd: str = "/work/alpha",
        folder: str = "proj",
        at: datetime = START,
        step: timedelta = timedelta(minutes=1),
    ):
        super().__init__(root, agent, cwd=cwd, folder=folder, at=at, step=step)
        self.path = root / folder / session / "subagents" / f"agent-{agent}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.parent_session = session
        self.agent = agent

    def _append(self, entry: dict, uuid: str | None = None) -> str:
        sidechain = {"isSidechain": True, "agentId": self.agent, "sessionId": self.parent_session}
        return super()._append({**sidechain, **entry}, uuid)

    def meta_file(self, raw: str | None = None, **fields) -> Path:
        """Write the meta file; `raw` writes exact text, for a broken one."""
        path = self.path.with_name(f"agent-{self.agent}.meta.json")
        found = {"agentType": "worker", "description": "a task", "spawnDepth": 1, "finished": True}
        path.write_text(raw if raw is not None else json.dumps({**found, **fields}))
        return path


def spawn(
    session: FakeSession, tid: str, description: str, kind: str = "worker", uuid=None, **extra
) -> str:
    """Add the parent's Agent tool call that launches a subagent."""
    use = {"description": description, "subagent_type": kind, "prompt": "the brief", **extra}
    call = {"type": "tool_use", "id": tid, "name": "Agent", "input": use}
    message = {"role": "assistant", "content": [call]}
    return session._append({"type": "assistant", "message": message}, uuid)


def spawn_result(
    session: FakeSession,
    tid: str,
    agent: str,
    status: str = "completed",
    error: bool = False,
    **extra,
) -> str:
    """Add the parent's result for an Agent call: the tool_result block and the top-level
    toolUseResult. An async launch is only an acknowledgement."""
    block = {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": "ok"}]}
    if error:
        block["is_error"] = True
    found = {"status": status, "agentId": agent, "agentType": "worker", **extra}
    if status == "async_launched":
        found = {"isAsync": True, "outputFile": "out", **found}
    return session._append(
        {"type": "user", "message": {"role": "user", "content": [block]}, "toolUseResult": found}
    )


def dump(db: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Return the store's contents without row numbers or file and read times, so two stores can be
    compared."""
    queries = {
        "sources": (
            "SELECT path, tool, session, folder, project, current_root, turn, inode, head, "
            "read_to, seen_size, error FROM sources ORDER BY path"
        ),
        "paths": "SELECT path, project FROM project_paths ORDER BY path",
        "events": (
            "SELECT session, ref, project, root, cwd, turn, at, who, how, text, byte FROM "
            "events ORDER BY session, ref"
        ),
        "work": (
            "SELECT session, ref, turn, project, cwd, at, byte FROM work WHERE hidden = 0 "
            "ORDER BY session, ref"
        ),
        "search": (
            "SELECT e.session, e.ref, s.text FROM events_search s JOIN events e ON e.id = "
            "s.rowid WHERE s.text != '' ORDER BY e.session, e.ref"
        ),
        "notes": (
            "SELECT session, event_ref, position, ref, project, named, type, text, target, "
            "at FROM notes ORDER BY session, event_ref, position"
        ),
        "problems": (
            "SELECT session, event_ref, kind, detail, at FROM problems ORDER BY session, "
            "event_ref, kind, detail"
        ),
        "actions": "SELECT ref, action FROM actions ORDER BY id",
    }
    return {name: [tuple(row) for row in db.execute(query)] for name, query in queries.items()}


def compute(db, now):
    """Return the view's notes and findings."""
    from tabstop.core.view import view

    seen = view(db, now)
    return seen.statuses, seen.findings


def call(session, command, tid, **extra):
    block = {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": command}}
    return session._append(
        {"type": "assistant", "message": {"role": "assistant", "content": [block]}, **extra}
    )


def answer(session, tid, text="ok", error=False):
    block = {
        "type": "tool_result",
        "tool_use_id": tid,
        "content": ("Exit code 1\n" if error else "") + text,
        "is_error": error,
    }
    return session._append({"type": "user", "message": {"role": "user", "content": [block]}})


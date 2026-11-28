"""Fake Codex homes in the real format: a state_5.sqlite with a threads table and rollout files, so
every Codex rule has known answers."""

import json
import os
import sqlite3
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import fake  # noqa: F401  (a new store reads everything unless a test narrows it)

MARK = "TOPSECRETMARKER"


def uid(number: int) -> str:
    return str(uuid.UUID(int=number))


def make_home(root: Path, name: str = "codex") -> Path:
    """Create a Codex home with an empty session list. Returns the real path of the home."""
    home = Path(os.path.realpath(root)) / name
    (home / "sessions").mkdir(parents=True)
    index(home, "state_5.sqlite")
    return home


def index(home: Path, file: str) -> Path:
    path = home / file
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL, "
        "created_at INTEGER NOT NULL DEFAULT 0, "
        "source TEXT NOT NULL DEFAULT 'cli', cwd TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', "
        "archived INTEGER NOT NULL DEFAULT 0, "
        "first_user_message TEXT NOT NULL DEFAULT '', originator TEXT)"
    )
    db.commit()
    db.close()
    return path


def rollout_path(home: Path, ident: str, day: str = "2026/11/01") -> Path:
    return home / "sessions" / day / f"rollout-{day.replace('/', '-')}T10-00-00-{ident}.jsonl"


def row(
    home: Path,
    ident: str,
    cwd: str,
    path: Path | None = None,
    originator: str | None = "codex_cli_rs",
    source: str = "cli",
    archived: int = 0,
    file: str = "state_5.sqlite",
) -> None:
    db = sqlite3.connect(home / file)
    db.execute(
        "INSERT OR REPLACE INTO threads (id, rollout_path, cwd, source, archived, originator, "
        "title, first_user_message) VALUES (?,?,?,?,?,?,?,?)",
        (
            ident,
            str(path or rollout_path(home, ident)),
            cwd,
            source,
            archived,
            originator,
            MARK + "title",
            MARK + "first",
        ),
    )
    db.commit()
    db.close()


def line(kind: str, payload: dict, at: str = "2026-11-01T10:00:00.000Z") -> bytes:
    return (json.dumps({"timestamp": at, "type": kind, "payload": payload}) + "\n").encode()


def meta(ident: str, cwd: str, originator: str | None = "codex_cli_rs", **extra) -> bytes:
    return line(
        "session_meta",
        {
            "id": ident,
            "cwd": cwd,
            "originator": originator or "",
            "source": "cli",
            "timestamp": "2026-11-01T10:00:00Z",
            **extra,
        },
    )


def context(cwd) -> bytes:
    return line("turn_context", {"cwd": cwd, "model": "m"})


def user_item(text: str, ident: str) -> bytes:
    return line(
        "event_msg",
        {
            "type": "item_completed",
            "thread_id": "t",
            "turn_id": "u",
            "item": {
                "type": "UserMessage",
                "id": ident,
                "content": [{"type": "text", "text": text, "text_elements": []}],
            },
        },
    )


def agent_item(text: str, ident: str, phase=None) -> bytes:
    item = {"type": "AgentMessage", "id": ident, "content": [{"type": "Text", "text": text}]}
    if phase:
        item["phase"] = phase
    return line(
        "event_msg", {"type": "item_completed", "thread_id": "t", "turn_id": "u", "item": item}
    )


def user_plain(text: str) -> bytes:
    return line(
        "event_msg",
        {"type": "user_message", "message": text, "text_elements": [], "local_images": []},
    )


def agent_plain(text: str, phase=None) -> bytes:
    return line("event_msg", {"type": "agent_message", "message": text, "phase": phase})


def noise() -> bytes:
    """Records Tabstop must ignore, one carrying a marker that must never be stored."""
    return (
        line(
            "response_item", {"type": "function_call", "name": "shell", "arguments": MARK + "-tool"}
        )
        + line("event_msg", {"type": "token_count", "info": {}})
        + line(
            "event_msg",
            {
                "type": "item_completed",
                "item": {
                    "type": "CommandExecution",
                    "id": "c1",
                    "command": ["ls"],
                    "aggregated_output": MARK + "-out",
                    "exit_code": 0,
                    "status": "completed",
                },
            },
        )
    )


def session(
    home: Path,
    number: int,
    cwd: str,
    records: list[bytes],
    originator: str | None = "codex_cli_rs",
    indexed: bool = True,
    day: str = "2026/11/01",
    with_meta: bool = True,
    **row_args,
) -> Path:
    """Write a rollout (its session_meta first) and, by default, its row in the index."""
    ident = uid(number)
    path = rollout_path(home, ident, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((meta(ident, cwd, originator) if with_meta else b"") + b"".join(records))
    if indexed:
        row(home, ident, cwd, path, originator, **row_args)
    return path


def append(path: Path, *records: bytes) -> None:
    with open(path, "ab") as file:
        file.write(b"".join(records))


def standard(home: Path, number: int, cwd: str, fmt: str = "items", **args) -> Path:
    """A small normal session: the person asks, the agent answers with a note."""
    if fmt == "items":
        records = [
            context(cwd),
            user_item("please add login", "u1"),
            noise(),
            agent_item("Added it.\n\ntabstop decided: use sessions", "a1", "final_answer"),
        ]
    else:
        records = [
            context(cwd),
            user_plain("please add login"),
            noise(),
            agent_plain("Added it.\n\ntabstop decided: use sessions", "final_answer"),
        ]
    return session(home, number, cwd, records, **args)


def oracle_bytes() -> bytes:
    """A fixed file for the digest oracle: the expected digests were computed once from the
    path-based helpers before they changed."""
    return b"".join(b"line %06d %s\n" % (number, b"x" * (number % 50)) for number in range(20000))


def task_started(at: str = "2026-11-01T10:00:00.000Z") -> bytes:
    return line("event_msg", {"type": "task_started", "turn_id": "u"}, at)


def task_complete(millis: int, at: str = "2026-11-01T10:01:30.000Z") -> bytes:
    payload = {"type": "task_complete", "turn_id": "u", "duration_ms": str(millis)}
    return line("event_msg", payload, at)


def turn_aborted(millis: int, at: str = "2026-11-01T10:01:30.000Z") -> bytes:
    payload = {"type": "turn_aborted", "turn_id": "u", "reason": "interrupted"}
    return line("event_msg", {**payload, "duration_ms": str(millis)}, at)


def token_count(total: int) -> bytes:
    info = {"total_token_usage": {"total_tokens": total}}
    return line("event_msg", {"type": "token_count", "info": info})


def subagent(
    home: Path, number: int, parent: int, cwd: str, path: str, records: list[bytes], depth: int = 1
) -> Path:
    """Write a Codex subagent's rollout and its row: a thread another thread spawned."""
    ident = uid(number)
    spawned = {
        "parent_thread_id": uid(parent),
        "depth": depth,
        "agent_path": path,
        "agent_nickname": "Kuhn",
        "agent_role": None,
    }
    source = {"subagent": {"thread_spawn": spawned}}
    found = rollout_path(home, ident)
    found.parent.mkdir(parents=True, exist_ok=True)
    first = meta(
        ident,
        cwd,
        "codex_exec",
        source=source,
        thread_source="subagent",
        parent_thread_id=uid(parent),
        forked_from_id=uid(parent),
    )
    found.write_bytes(first + b"".join(records))
    row(home, ident, cwd, found, "codex_exec", source=json.dumps(source))
    return found

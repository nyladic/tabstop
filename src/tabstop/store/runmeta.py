"""Subagent intake: what a child's meta file says, and whether its transcript may be opened."""

import os
import sqlite3
import stat as stat_module
from datetime import datetime
from pathlib import Path

from tabstop.core import jsontext
from tabstop.core.clip import stored
from tabstop.core.safeopen import open_regular
from tabstop.core.slim import dataclass
from tabstop.ingest.runscan import top_of

from .ingest import record_problem
from .runs import (
    ERASED,
    FIRST_RECORD,
    OUTSIDE,
    buried,
    bury,
    child_names,
    ensure,
    grave_key,
    inside,
    live,
    put,
    run_key,
)
from .transactions import writing


@dataclass(frozen=True)
class Meta:
    """What a subagent's meta file said, and its stamp."""

    found: dict
    stamp: str
    broken: bool


def meta_stamp(path: Path) -> str:
    """The stamp `read_meta` gives, from the meta file's size and time alone, opening nothing."""
    try:
        seen = os.lstat(meta_name(path))
    except OSError:
        return "-"
    return f"{seen.st_size}:{seen.st_mtime_ns}" if stat_module.S_ISREG(seen.st_mode) else "-"


def meta_name(path: Path) -> Path:
    return path.with_name(path.name.removesuffix(".jsonl") + ".meta.json")


def read_meta(path: Path) -> Meta:
    """Read the meta file beside a subagent transcript, at most 64 KB. Never raises."""
    name = meta_name(path)
    try:
        seen = os.lstat(name)
        if not stat_module.S_ISREG(seen.st_mode):
            return Meta({}, "-", False)
        stamp = f"{seen.st_size}:{seen.st_mtime_ns}"
        with open_regular(name) as file:
            data = file.read(FIRST_RECORD + 1)
        found = jsontext.loads(data) if len(data) <= FIRST_RECORD else None
    except OSError:
        return Meta({}, "-", False)
    except ValueError:
        found = None
    return Meta(found if isinstance(found, dict) else {}, stamp, not isinstance(found, dict))


def first_cwd(path: Path) -> str:
    """The folder named by a transcript's first record, reading nothing more."""
    try:
        with open_regular(path) as file:
            entry = jsontext.loads(file.readline(FIRST_RECORD))
    except (OSError, ValueError):
        return ""
    cwd = entry.get("cwd") if isinstance(entry, dict) else ""
    return cwd if isinstance(cwd, str) else ""


def admit_child(db: sqlite3.Connection, path: Path) -> bool:
    """Decide whether a subagent transcript may be opened, and keep what its meta file says.

    The order is fixed: the meta file, then its folder against the installed folders, then (with
    no usable folder in the meta) the transcript's first record. Nothing is opened before that.
    """
    try:
        seen = os.lstat(path)
    except OSError:
        return False
    if not stat_module.S_ISREG(seen.st_mode):
        return False
    session, agent = child_names(path)
    meta = read_meta(path)
    row = db.execute(
        "SELECT * FROM agent_runs WHERE run_id = ?", (run_key(session, agent),)
    ).fetchone()
    if row and not row["hidden"] and row["meta_stamp"] == meta.stamp:
        return True
    found = meta.found
    tool_use = found.get("toolUseId")
    if not isinstance(tool_use, str):
        tool_use = ""
    grave = buried(db, session, agent, tool_use)
    if grave == ERASED:
        return False
    where = child_folder(path, found)
    verdict = inside(db, where) if where else OUTSIDE
    if verdict:
        if grave != verdict:
            with writing(db):
                shut_child(db, session, agent, tool_use, verdict)
        return False
    with writing(db):
        if grave:
            lift(db, session, agent, tool_use)
        keep_meta(db, session, agent, tool_use, meta, where)
    return True


def child_folder(path: Path, found: dict) -> str:
    """The folder that decides whether a child is read: the meta file's, else the first record's."""
    named = next((found[k] for k in ("worktreePath", "cwd") if isinstance(found.get(k), str)), "")
    return named or first_cwd(path)


def lift(db: sqlite3.Connection, session: str, agent: str, tool_use: str) -> None:
    """Take away the grave of a child that now lies inside the installed folders."""
    keys = [grave_key(session, name) for name in (agent, tool_use) if name]
    db.execute(
        f"DELETE FROM agent_runs WHERE session = ? AND hidden > ? AND run_id IN "
        f"({','.join('?' * len(keys))})",
        (session, ERASED, *keys),
    )


def shut_child(db, session: str, agent: str, tool_use: str, verdict: int) -> None:
    """Forget a child that lies outside the installed folders, keeping only a count."""
    row = live(db, session, agent, tool_use) or {
        "run_id": "",
        "agent_id": agent,
        "spawn_ref": tool_use,
        "session": session,
        "tool": "claude",
        "kind": "subagent",
        "parent_run": session,
    }
    bury(db, row, verdict)


def keep_meta(db, session: str, agent: str, tool_use: str, meta: Meta, folder: str) -> None:
    """Store the run's facts from its meta file, and the folder it was admitted for."""
    found = meta.found
    if meta.broken:
        record_problem(
            db,
            session,
            "agent-meta",
            "a subagent's meta file could not be read",
            datetime.now().isoformat(),
        )
    run_id = ensure(db, session, agent, tool_use)
    real = os.path.realpath(folder)
    tree = found.get("worktreePath")
    if not isinstance(tree, str):
        tree = ""
    depth = found.get("spawnDepth") if isinstance(found.get("spawnDepth"), int) else 1
    kind = found.get("agentType")
    if not isinstance(kind, str):
        kind = ""
    about = found.get("description")
    if not isinstance(about, str):
        about = ""
    over = {
        "meta_stamp": meta.stamp,
        "finished": int(found.get("finished") is True),
        "stopped_by_user": int(found.get("stoppedByUser") is True),
        "worktree": os.path.realpath(tree) if tree else top_of(real),
    }
    if kind:
        over["type"] = kind
    fill = {"task": stored(" ".join(about.split())), "depth": depth, "cwd": real}
    if tool_use:
        fill["spawn_ref"] = tool_use
    put(db, run_id, fill=fill, over=over)
    db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (real,))


def drop_outside(db: sqlite3.Connection, scope: list[str]) -> None:
    """Take the queued files the scope does not admit off the replay queue, so the queue holds only
    what is still to read. Nothing is lost: a main transcript keeps no agent cursor until its runs
    are read, so it is read from its start if it comes back into the scope, and a subagent file
    forgets its test cursor so it is too. The scope is asked once per folder: for a Claude
    transcript it decides from the folder alone."""
    from .paths import is_rollout_name, is_subagent_file, owning_session
    from .scope import readable

    verdicts, outside = {}, []
    for (path,) in db.execute("SELECT path FROM agent_replay").fetchall():
        file = Path(path)
        if is_rollout_name(file):
            admitted = readable(db, file, scope)
        else:
            folder = Path(owning_session(file)[1]).parent
            if folder not in verdicts:
                verdicts[folder] = readable(db, file, scope)
            admitted = verdicts[folder]
        if not admitted:
            outside.append(path)
    if not outside:
        return
    with writing(db):
        for path in outside:
            db.execute("DELETE FROM agent_replay WHERE path = ?", (path,))
            if is_subagent_file(Path(path)):
                db.execute("DELETE FROM test_cursors WHERE path = ?", (path,))


def drop_gone(db: sqlite3.Connection) -> None:
    """Drop the replay entries whose file is gone, each with one problem and no content."""
    for row in db.execute("SELECT path FROM agent_replay").fetchall():
        if os.path.lexists(row["path"]):
            continue
        with writing(db):
            db.execute("DELETE FROM agent_replay WHERE path = ?", (row["path"],))
            record_problem(
                db,
                Path(row["path"]).stem,
                "agent-replay",
                "a transcript was gone before it could be read again",
                datetime.now().isoformat(),
            )

"""Run rows for Codex threads, from each rollout's first meta and its task records."""

import os
import sqlite3
from datetime import datetime, timezone

from tabstop.core.projects import is_ignored, project_id
from tabstop.ingest.runscan import top_of

from .runs import put


def keep_codex(db: sqlite3.Connection, adm, scan, fresh: bool, ignored: list) -> None:
    """Inside a Codex batch's transaction: the thread's run. A subagent thread is never kept as
    conversation."""
    if is_ignored(adm.cwd, ignored):
        return
    facts, run_id = scan.facts, f"codex:{adm.id}"
    kind = "subagent" if adm.subagent else "main"
    db.execute(
        "INSERT OR IGNORE INTO agent_runs (run_id, tool, session, agent_id, kind) "
        "VALUES (?, 'codex', ?, ?, ?)",
        (run_id, adm.session, adm.id, kind),
    )
    fill = {"started_at": facts.first_at, "cwd": adm.cwd, "project": project_id(scan.root)}
    if adm.subagent:
        fill |= subagent_fields(adm, spawn_of(facts.meta))
    if top_of(adm.cwd):
        fill["worktree"] = top_of(adm.cwd)
    put(
        db,
        run_id,
        fill=fill,
        later={"last_at": facts.last_at},
        over={**result_of(facts), "meta_stamp": written(adm.path)},
    )
    if facts.duration_ms:
        put_duration(db, run_id, facts.duration_ms, fresh)
    db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (adm.cwd,))
    if scan.root:
        db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            (scan.root, project_id(scan.root)),
        )


def written(path: str) -> str:
    """When the rollout was last written to, which is when its run was last active."""
    try:
        stamp = os.stat(path).st_mtime
    except OSError:
        return ""
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def subagent_fields(adm, spawn: dict) -> dict:
    path = spawn.get("agent_path")
    if not isinstance(path, str):
        path = ""
    name = path.rsplit("/", 1)[-1]
    return {
        "parent_run": f"codex:{adm.parent}" if adm.parent else "",
        "type": f"codex/{name}",
        "task": name.replace("_", " "),
        "depth": spawn.get("depth") if isinstance(spawn.get("depth"), int) else 1,
    }


def spawn_of(meta: dict) -> dict:
    """The thread_spawn record of a subagent's first meta, or an empty one."""
    found = meta.get("source")
    for step in ("subagent", "thread_spawn"):
        found = found.get(step) if isinstance(found, dict) else None
    return found if isinstance(found, dict) else {}


def result_of(facts) -> dict:
    over = {}
    if facts.status:
        over["result_status"] = facts.status
        over["ended_at"] = facts.status_at if facts.status != "started" else ""
    if facts.tokens is not None:
        over |= {"tokens": facts.tokens, "token_source": "codex"}
    return over


def put_duration(db: sqlite3.Connection, run_id: str, length: int, fresh: bool) -> None:
    """A read from the start sets a thread's time; a later read adds what it found."""
    if fresh:
        put(db, run_id, over={"duration_ms": length})
    else:
        db.execute(
            "UPDATE agent_runs SET duration_ms = COALESCE(duration_ms, 0) + ? WHERE run_id = ?",
            (length, run_id),
        )

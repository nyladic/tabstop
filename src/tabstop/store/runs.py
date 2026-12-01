"""Run rows: what each agent run did, written inside the batch that read it.

A run is a main session, a Claude Code subagent or a Codex thread. A spawn the parent has seen but
whose child is not known yet is a stub row keyed by its tool call. A run the user erased, or that
lies outside the installed folders, leaves a grave: a hidden row of ids only, so a later read skips
it without storing anything about it.
"""

import hashlib
import os
import sqlite3
import stat as stat_module
from datetime import datetime, timedelta
from pathlib import Path

from tabstop.core import jsontext
from tabstop.core.projects import Scope, is_ignored, project_id
from tabstop.ingest.runscan import RunFacts, top_of

from .scope import ignored_paths, readable, scope_folders

ERASED, OUTSIDE, SHUT = 1, 2, 3
FIRST_RECORD = 64 * 1024
FAILED_STATUS = ("failed", "error")
CARRIED = ("type", "depth", "result_status", "tokens", "duration_ms", "ended_at", "last_at")


def run_key(session: str, agent: str) -> str:
    return f"{session}/{agent}"


def spawn_key(session: str, tool_use: str) -> str:
    return f"{session}/spawn:{tool_use}"


def grave_key(session: str, name: str) -> str:
    return f"{session}/x:{hashlib.sha1(name.encode()).hexdigest()[:10]}"


def child_names(path: Path) -> tuple[str, str]:
    """The session folder's name and the agent id a subagent file is named for."""
    return path.parent.parent.name, path.stem.removeprefix("agent-")


def put(db: sqlite3.Connection, run_id: str, fill=None, over=None, later=None) -> None:
    """Set columns of one run: `fill` only where empty, `over` always, `later` when newer."""
    assigns, values = [], []
    for column, value in (fill or {}).items():
        empty = f"{column} IS NULL OR {column} = '' OR {column} = 0"
        assigns.append(f"{column} = CASE WHEN {empty} THEN ? ELSE {column} END")
        values.append(value)
    for column, value in (over or {}).items():
        assigns.append(f"{column} = ?")
        values.append(value)
    for column, value in (later or {}).items():
        assigns.append(f"{column} = max({column}, ?)")
        values.append(value)
    if assigns:
        db.execute(
            f"UPDATE agent_runs SET {', '.join(assigns)} WHERE run_id = ?", (*values, run_id)
        )


def live(db: sqlite3.Connection, session: str, agent: str = "", tool_use: str = ""):
    """The one live row of a run, by its run id, else by the tool call that spawned it."""
    if agent:
        found = db.execute(
            "SELECT * FROM agent_runs WHERE run_id = ? AND hidden = 0", (run_key(session, agent),)
        ).fetchone()
        if found:
            return found
    if tool_use:
        return db.execute(
            "SELECT * FROM agent_runs WHERE session = ? AND spawn_ref = ? AND hidden = 0 "
            "ORDER BY run_id LIMIT 1",
            (session, tool_use),
        ).fetchone()
    return None


def ensure(db: sqlite3.Connection, session: str, agent: str, tool_use: str) -> str:
    """The run id of a run's one live row, made when none exists. A stub made from the parent's
    spawn call joins the run once the agent id is known."""
    if not agent:
        found = live(db, session, "", tool_use)
        if found:
            return found["run_id"]
        run_id = spawn_key(session, tool_use)
        db.execute(
            "INSERT OR IGNORE INTO agent_runs (run_id, tool, session, kind) "
            "VALUES (?, 'claude', ?, 'subagent')",
            (run_id, session),
        )
        return run_id
    run_id = run_key(session, agent)
    db.execute(
        "INSERT OR IGNORE INTO agent_runs (run_id, tool, session, agent_id, kind) "
        "VALUES (?, 'claude', ?, ?, 'subagent')",
        (run_id, session, agent),
    )
    stub = live(db, session, "", tool_use) if tool_use else None
    if stub and stub["run_id"] != run_id:
        join(db, run_id, stub)
    return run_id


def join(db: sqlite3.Connection, run_id: str, stub) -> None:
    """Fold a stub's facts into the run it turned out to be, and drop the stub."""
    over = {c: stub[c] for c in ("parent_run", "spawn_ref", "event_ref", "task") if stub[c]}
    put(db, run_id, fill={c: stub[c] for c in CARRIED}, over=over)
    db.execute("DELETE FROM agent_runs WHERE run_id = ?", (stub["run_id"],))


def buried(db: sqlite3.Connection, session: str, agent: str, tool_use: str) -> int:
    """0 for a live run, else why a grave stands for it: erased, outside or shut out."""
    keys = [grave_key(session, name) for name in (agent, tool_use) if name]
    found = db.execute(
        f"SELECT hidden FROM agent_runs WHERE session = ? AND hidden > 0 AND (run_id IN "
        f"({','.join('?' * len(keys))}) OR (spawn_ref != '' AND spawn_ref = ?)) "
        "ORDER BY hidden LIMIT 1",
        (session, *keys, tool_use),
    ).fetchone()
    return found["hidden"] if found else 0


def bury(db: sqlite3.Connection, row, hidden: int) -> None:
    """Delete a run with everything stored for it and its descendants, leaving a grave."""
    for child in db.execute(
        "SELECT * FROM agent_runs WHERE parent_run = ? AND hidden = 0", (row["run_id"],)
    ).fetchall():
        bury(db, child, hidden)
    for table in ("agent_edits", "agent_commits", "agent_pending"):
        db.execute(f"DELETE FROM {table} WHERE run_id = ?", (row["run_id"],))
    if row["agent_id"]:
        for table in ("test_runs", "pending_tests"):
            db.execute(
                f"DELETE FROM {table} WHERE session = ? AND agent = ?",
                (row["session"], row["agent_id"]),
            )
    db.execute("DELETE FROM agent_runs WHERE run_id = ?", (row["run_id"],))
    name = row["agent_id"] or row["spawn_ref"]
    if not name:
        return
    parent = row["parent_run"] if hidden == OUTSIDE else ""
    db.execute(
        "INSERT OR REPLACE INTO agent_runs (run_id, tool, session, spawn_ref, parent_run, kind, "
        "hidden) VALUES (?,?,?,?,?,?,?)",
        (
            grave_key(row["session"], name),
            row["tool"],
            row["session"],
            row["spawn_ref"],
            parent,
            row["kind"],
            hidden,
        ),
    )
    if parent:
        db.execute(
            "UPDATE agent_runs SET outside_children = (SELECT COUNT(*) FROM agent_runs WHERE "
            "hidden = ? AND parent_run = ?) WHERE run_id = ?",
            (OUTSIDE, parent, parent),
        )


def erase(db: sqlite3.Connection, ref: str) -> None:
    """Remove what one erased entry made: edits and commits it holds, and any run it spawned."""
    for table in ("agent_edits", "agent_commits", "agent_pending"):
        db.execute(f"DELETE FROM {table} WHERE event_ref = ?", (ref,))
    for row in db.execute(
        "SELECT * FROM agent_runs WHERE event_ref = ? AND hidden = 0", (ref,)
    ).fetchall():
        bury(db, row, ERASED)


def holds(db: sqlite3.Connection, ref: str) -> bool:
    """Whether a run, edit, commit or test run was made by this entry, or the entry sits unread in a
    transcript, so erasing it now keeps it out when it is read."""
    found = db.execute(
        "SELECT 1 FROM agent_runs WHERE event_ref = ? UNION SELECT 1 FROM agent_edits WHERE "
        "event_ref = ? UNION SELECT 1 FROM agent_commits WHERE event_ref = ? UNION SELECT 1 FROM "
        "test_runs WHERE event_ref = ?",
        (ref, ref, ref, ref),
    ).fetchone()
    return found is not None or unread_holds(db, ref)


def unread_holds(db: sqlite3.Connection, ref: str) -> bool:
    """Whether the unread bytes of a transcript that may still be read hold an entry with this id.
    A source is looked at only as the normal scoped admission allows, and never through a link."""
    needle = ref.encode()
    scope, ignored = scope_folders(db), ignored_paths(db)
    for row in db.execute(
        "SELECT s.path, s.current_cwd, MIN(s.read_to, COALESCE(c.read_to, 0)) AS at FROM sources s "
        "LEFT JOIN agent_cursors c ON c.path = s.path WHERE s.tool = 'claude'"
    ).fetchall():
        path = Path(row["path"])
        if is_ignored(row["current_cwd"], ignored) or not readable(db, path, scope):
            continue
        if any(_uuid(line) == ref for line in tail_lines(path, row["at"], needle)):
            return True
    return False


def tail_lines(path: Path, start: int, needle: bytes) -> list[bytes]:
    try:
        if stat_module.S_ISLNK(os.lstat(path).st_mode):
            return []
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as file:
            file.seek(start)
            return [line for line in file if needle in line]
    except OSError:
        return []


def _uuid(line: bytes) -> str:
    try:
        entry = jsontext.loads(line)
    except ValueError:
        return ""
    return entry.get("uuid", "") if isinstance(entry, dict) else ""


def inside(db: sqlite3.Connection, cwd: str) -> int:
    """0 when a folder is inside the installed folders and not ignored, else why not."""
    real = os.path.realpath(cwd)
    if is_ignored(real, ignored_paths(db)):
        return SHUT
    return 0 if Scope(scope_folders(db)).allows(real) else OUTSIDE


def moment(at: str) -> datetime | None:
    try:
        return datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None


def keep_main(db, session: str, scan, erased: set, ignored: list, scope) -> None:
    """Inside a batch's transaction: the main session's run, its edits and the spawns it made."""
    facts = scan.runs
    if (
        not facts.first_cwd
        or is_ignored(facts.first_cwd, ignored)
        or not scope.allows(facts.first_cwd)
    ):
        return
    db.execute(
        "INSERT OR IGNORE INTO agent_runs (run_id, tool, session, agent_id, kind) "
        "VALUES (?, 'claude', ?, ?, 'main')",
        (session, session, session),
    )
    keep_facts(db, session, session, facts, erased, ignored, scope)


def keep_child(db, path: Path, scan, erased: set, ignored: list, scope, fresh=False) -> None:
    """Inside a subagent batch's transaction: this run's own edits, commits, times, turns and
    spawns. `fresh` says the batch starts at the file's first byte."""
    session, agent = child_names(path)
    run_id = ensure(db, session, agent, "")
    facts = scan.runs
    put(db, run_id, fill={"event_ref": facts.first_ref})
    keep_facts(db, run_id, session, facts, erased, ignored, scope)
    keep_turns(db, run_id, facts.turns, fresh)


def span_ms(first: str, last: str) -> int:
    start, stop = moment(first), moment(last)
    return max(int((stop - start).total_seconds() * 1000), 0) if start and stop else 0


def keep_turns(db, run_id: str, turns: list, fresh: bool) -> None:
    """Add a batch's turns to the run's: `active_ms` sums the closed ones, `turn_at` and
    `turn_last` hold the one still open. A read from the first byte counts again from nothing. A
    run an older Tabstop read keeps no count, because its earlier turns are unknown."""
    row = db.execute(
        "SELECT active_ms, turn_at, turn_last FROM agent_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None or (not fresh and (row["active_ms"] is None or not turns)):
        return
    done, start, last = (
        (0, "", "") if fresh else (row["active_ms"], row["turn_at"], row["turn_last"])
    )
    for opened, first, end in turns:
        if start and not opened:
            last = max(last, end)
            continue
        if start:
            done += span_ms(start, last)
        start, last = first, end
    put(db, run_id, over={"active_ms": done, "turn_at": start, "turn_last": last})


def keep_facts(db, run_id: str, session: str, facts: RunFacts, erased: set, ignored, scope) -> None:
    root = facts.first_root
    top = top_of(facts.first_cwd)
    fill = {"started_at": facts.first_at, "cwd": facts.first_cwd, "project": project_id(root)}
    if top:
        fill["worktree"] = top
        db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            (root, project_id(root)),
        )
    put(db, run_id, fill=fill, later={"last_at": facts.last_at})
    if facts.first_cwd:
        db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (facts.first_cwd,))
    keep_edits(db, run_id, facts, erased, ignored, scope)
    keep_commits(db, run_id, facts, erased)
    keep_spawns(db, session, run_id, facts, erased)


def keep_edits(db, run_id: str, facts: RunFacts, erased: set, ignored, scope) -> None:
    for edit in facts.edits:
        if edit.event_ref in erased or is_ignored(edit.cwd, ignored) or not scope.allows(edit.cwd):
            continue
        state = (
            "pending"
            if edit.call_id not in facts.outcomes
            else ("failed" if facts.outcomes[edit.call_id] else "ok")
        )
        db.execute(
            "INSERT OR IGNORE INTO agent_edits (run_id, path, outside, call_id, result_state, "
            "event_ref, at, byte) VALUES (?,?,?,?,?,?,?,?)",
            (
                run_id,
                edit.path,
                edit.outside,
                edit.call_id,
                state,
                edit.event_ref,
                edit.at,
                edit.byte,
            ),
        )
    waiting = {
        row[0]
        for row in db.execute(
            "SELECT call_id FROM agent_edits WHERE run_id = ? AND result_state = 'pending'",
            (run_id,),
        )
    }
    for call_id in waiting & facts.outcomes.keys():
        db.execute(
            "UPDATE agent_edits SET result_state = ? WHERE run_id = ? AND call_id = ?",
            ("failed" if facts.outcomes[call_id] else "ok", run_id, call_id),
        )


def keep_commits(db, run_id: str, facts: RunFacts, erased: set) -> None:
    """Record each commit call's sha. A call whose result has not come yet waits in agent_pending
    for a later batch or process."""
    for call_id, (ref, at) in facts.commit_calls.items():
        if ref in erased:
            continue
        if call_id in facts.commits:
            add_commit(db, run_id, facts.commits[call_id], ref, at)
        elif call_id not in facts.outcomes:
            db.execute(
                "INSERT OR IGNORE INTO agent_pending VALUES (?,?,?,?)", (run_id, call_id, ref, at)
            )
    for call_id in facts.waiting & facts.outcomes.keys():
        row = db.execute(
            "SELECT event_ref, at FROM agent_pending WHERE run_id = ? AND call_id = ?",
            (run_id, call_id),
        ).fetchone()
        db.execute("DELETE FROM agent_pending WHERE run_id = ? AND call_id = ?", (run_id, call_id))
        if row and call_id in facts.commits and row["event_ref"] not in erased:
            add_commit(db, run_id, facts.commits[call_id], row["event_ref"], row["at"])


def add_commit(db, run_id: str, sha: str, ref: str, at: str) -> None:
    db.execute("INSERT OR IGNORE INTO agent_commits VALUES (?,?,?,?)", (run_id, sha, ref, at))


def pending_commits(db: sqlite3.Connection, run_id: str) -> frozenset:
    """The commit calls of a run that still wait for their result."""
    return frozenset(
        row[0]
        for row in db.execute("SELECT call_id FROM agent_pending WHERE run_id = ?", (run_id,))
    )


def waiting_commits(db: sqlite3.Connection, path: Path) -> frozenset:
    return pending_commits(db, run_key(*child_names(path)))


def keep_spawns(db, session: str, parent: str, facts: RunFacts, erased: set) -> None:
    """The runs a file's spawn calls started and the results that came back for them."""
    depth = (
        db.execute("SELECT depth FROM agent_runs WHERE run_id = ?", (parent,)).fetchone() or [0]
    )[0]
    for spawn in facts.spawns:
        if spawn.event_ref in erased:
            row = live(db, session, "", spawn.id) or {
                "run_id": "",
                "agent_id": "",
                "spawn_ref": spawn.id,
                "session": session,
                "tool": "claude",
                "kind": "subagent",
                "parent_run": parent,
            }
            bury(db, row, ERASED)
        elif not buried(db, session, "", spawn.id):
            run_id = ensure(db, session, "", spawn.id)
            over = {"parent_run": parent, "spawn_ref": spawn.id, "event_ref": spawn.event_ref}
            put(
                db,
                run_id,
                fill={"depth": depth + 1, "type": spawn.type},
                over={**over, **({"task": spawn.task} if spawn.task else {})},
            )
    for back in facts.returns:
        if not buried(db, session, back.agent, back.id):
            keep_return(db, session, parent, back)
    for found in [i for i, failed in facts.outcomes.items() if failed]:
        db.execute(
            "UPDATE agent_runs SET result_error = 1, result_status = 'none' WHERE session = ? "
            "AND spawn_ref = ? AND result_status = '' AND hidden = 0",
            (session, found),
        )


def keep_return(db, session: str, parent: str, back) -> None:
    """A parent's result for a spawn. A launch acknowledgement says nothing about the run's time;
    a result after a completed or failed one never undoes it."""
    run_id = ensure(db, session, back.agent, back.id)
    ack = back.status == "async_launched"
    held = db.execute(
        "SELECT result_status, result_error FROM agent_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    fill = {"type": back.type, "parent_run": parent}
    if not ack:
        fill["last_at"] = back.at
        end, length = moment(back.at), back.duration_ms
        if end and length is not None:
            fill["started_at"] = (
                (end - timedelta(milliseconds=length)).isoformat().replace("+00:00", "Z")
            )
    if held["result_error"] or held["result_status"] in ("completed", *FAILED_STATUS):
        return put(db, run_id, fill=fill)
    over = {"result_status": back.status or "none", "result_error": int(back.is_error)}
    if not ack:
        over["ended_at"] = back.at
    if back.tokens is not None:
        over.update(tokens=back.tokens, token_source="claude-code")
    if back.duration_ms is not None and not ack:
        over["duration_ms"] = back.duration_ms
    put(db, run_id, fill=fill, over=over)

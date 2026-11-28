"""Which agents ran, what each did and what its recorded evidence says. Recorded facts only."""

import os
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tabstop.core import agentgit, proof, testruns, textclean
from tabstop.core.slim import dataclass, field
from tabstop.render.text import first_sentence, note_text

ACTIVE_SECONDS = 600
RECENT_FAILURE = timedelta(hours=24)
MIN_ID = 7
PASSED = ("passed", "output says passed")
FAILED = ("failed", "output says failed")
STATES = ("done", "running", "failed", "stopped", "no-result")
FAILED_STATUS = ("failed", "error")
CODEX_STATES = {"complete": ("done", "complete"), "aborted": ("stopped", "interrupted")}


@dataclass
class Listing:
    """What one command shows: the runs in display order and what the heading counts."""

    since: str
    until: str
    scope: str
    project: str | None
    runs: list = field(default_factory=list)
    outside: int = 0
    rereading: bool = False
    rows: dict = field(default_factory=dict)
    levels: dict = field(default_factory=dict)

    @property
    def counts(self) -> dict:
        found = Counter(run["state"] for run in self.runs)
        return {
            "agents": len(self.runs),
            **{state.replace("-", "_"): found[state] for state in STATES},
        }


def parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def known_time(value: str) -> datetime:
    """A stored time, which always reads."""
    moment = parse_time(value)
    assert moment is not None
    return moment


def utc_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def short_ids(ids: list[str]) -> dict[str, str]:
    """The shortest suffix of each agent id, at least 7 characters, that no other id shares."""
    shown = {i: i for i in ids if len(i) <= MIN_ID}
    waiting = set(ids) - shown.keys()
    for size in range(MIN_ID, max(map(len, ids), default=0) + 1):
        counts = Counter(i[-size:] for i in ids)
        for one in [i for i in waiting if counts[i[-size:]] == 1 or size >= len(i)]:
            shown[one] = one[-size:]
            waiting.discard(one)
    return shown


def stored_runs(db: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every run the person may see, whatever its date. Needs the snapshot's allowed folders."""
    testruns.allow_folders(db)
    return db.execute(
        "SELECT * FROM agent_runs WHERE hidden = 0 AND cwd IN (SELECT cwd FROM allowed_folders) "
        "AND (started_at != '' OR result_status != '') ORDER BY started_at, run_id"
    ).fetchall()


def written(row: sqlite3.Row) -> str:
    """When a run's file was last written to: for a Codex thread the rollout's write time, which
    only decides whether the run is listed and whether it is running, never what it reports."""
    return max(row["last_at"], row["meta_stamp"] if row["tool"] == "codex" else "")


def judge(row: sqlite3.Row, now: datetime) -> tuple[str, str, bool]:
    """A run's state, the closed reason for it and whether it rests on the clock. Only `running`
    does; silence is never an outcome."""
    last = parse_time(written(row))
    recent = last is not None and (now - last).total_seconds() <= ACTIVE_SECONDS
    status = row["result_status"]
    if row["tool"] == "codex" and row["kind"] == "subagent":
        found = CODEX_STATES.get(status)
        if found:
            return (*found, False)
    elif row["kind"] == "subagent":
        found = _claude_state(row, status)
        if found:
            return (*found, False)
    if recent:
        return "running", "active", True
    return "no-result", "none", False


def _claude_state(row: sqlite3.Row, status: str) -> tuple[str, str] | None:
    if row["result_error"]:
        return "failed", "error-result"
    if status in FAILED_STATUS:
        return "failed", "error-status"
    if row["stopped_by_user"]:
        return "stopped", "by-you"
    if status == "completed":
        return "done", "result"
    if row["finished"]:
        return "done", "finished"
    return None


def edits_of(db: sqlite3.Connection, run_ids: list[str]) -> dict[str, list]:
    found: dict[str, list] = {i: [] for i in run_ids}
    for start in range(0, len(run_ids), 500):
        chunk = run_ids[start : start + 500]
        for row in db.execute(
            "SELECT run_id, path, outside, result_state, at FROM agent_edits WHERE run_id IN "
            f"({','.join('?' * len(chunk))}) ORDER BY at, byte",
            chunk,
        ):
            found[row["run_id"]].append(row)
    return found


def edit_part(rows: list) -> dict:
    ok = [r for r in rows if r["result_state"] == "ok"]
    files = sorted({r["path"] for r in ok if r["path"]})
    return {
        "known": True,
        "count": len(ok),
        "pending": sum(r["result_state"] == "pending" for r in rows),
        "failed": sum(r["result_state"] == "failed" for r in rows),
        "files": files,
        "outside": sum(bool(r["outside"]) for r in ok),  # counted in "count"; no path is kept
    }


def test_part(db: sqlite3.Connection, row: sqlite3.Row, rows: list) -> dict:
    """The run's own tests against its own successful edits of code, by the rules of `check`: a
    docs edit needs no run, so `docs_edits` counts those after the newest run (all with none)."""
    mine = [r for r in rows if r["result_state"] == "ok" and not r["outside"]]
    ok = [parse_time(r["at"]) for r in mine if not proof.is_doc(r["path"])]
    docs = [parse_time(r["at"]) for r in mine if proof.is_doc(r["path"])]
    state = {"known": True, "state": "none", "passed_at": None, "run_at": None, "docs_edits": 0}
    # The runs are read before a docs-only run returns, so its count leaves out covered docs.
    runs = db.execute(
        "SELECT at, result FROM test_runs WHERE session = ? AND agent = ? AND hidden = 0 "
        "AND result IN (?,?,?,?) ORDER BY at, id",
        (row["session"], row["agent_id"] if row["kind"] == "subagent" else "", *PASSED, *FAILED),
    ).fetchall()
    ran = parse_time(runs[-1]["at"]) if runs else None
    state["docs_edits"] = sum(not runs or t is None or ran is None or t > ran for t in docs)
    if not ok:
        return state
    last_edit = max((t for t in ok if t), default=None)
    if not runs:
        return {**state, "state": "unrun"}
    newest = runs[-1]
    passed = [r["at"] for r in runs if r["result"] in PASSED]
    state["run_at"] = utc_text(known_time(newest["at"]))
    state["passed_at"] = utc_text(known_time(passed[-1])) if passed else None
    after = last_edit is None or (parse_time(newest["at"]) or last_edit) > last_edit
    state["state"] = "stale" if not after else "failed" if newest["result"] in FAILED else "ok"
    return state


def unknown_part(*members: str) -> dict:
    return {"known": False, **dict.fromkeys(members)}


def main_task(db: sqlite3.Connection, session: str) -> str:
    """A session's first typed prompt, as its first sentence."""
    found = db.execute(
        "SELECT text FROM events WHERE session = ? AND who = 'you' AND how = 'typed' "
        "ORDER BY at, byte LIMIT 1",
        (session,),
    ).fetchone()
    return note_text(first_sentence(found["text"] if found else "")) or "(no prompt recorded)"


def task_of(db: sqlite3.Connection, row: sqlite3.Row) -> str:
    if row["kind"] == "main":
        return main_task(db, row["session"])
    return row["task"] or "(no description)"


def type_of(row: sqlite3.Row) -> str:
    if row["kind"] == "main":
        return row["tool"] if row["tool"] == "codex" else "main"
    return row["type"] or "agent"


def millis(start: datetime | None, stop: datetime | None) -> int | None:
    return int((stop - start).total_seconds() * 1000) if start and stop else None


def active_of(row: sqlite3.Row) -> int | None:
    """A Claude Code run's turns added up, from its own transcript: the closed ones and the one
    still open. None when its turns were never read."""
    if row["tool"] != "claude" or row["active_ms"] is None or not row["turn_at"]:
        return None
    open_turn = millis(parse_time(row["turn_at"]), parse_time(row["turn_last"]))
    return row["active_ms"] + max(open_turn or 0, 0)


def _span(row: sqlite3.Row, state: str, active: int | None) -> tuple:
    """The end time, duration and span a finished run shows; a run with no end shows none. The
    duration is the run's active time when its turns were read, else the parent's recorded one
    (or Codex's), else the span. The span runs between the start and end the detail shows."""
    if state not in ("done", "failed", "stopped"):
        return None, None, None
    end = row["ended_at"] or row["last_at"]
    start, stop = parse_time(row["started_at"]), parse_time(end)
    span = millis(start, stop)
    length = active if active is not None else row["duration_ms"]
    if length is None:
        length = span
    return (utc_text(stop) if stop else None), length, span


def entry_of(db, row, ids, by_id, kids, now, edits) -> dict:
    """One run as the JSON object every view shares, before git is asked."""
    state, reason, estimate = judge(row, now)
    active = active_of(row)
    ended, length, span = _span(row, state, active)
    codex = row["tool"] == "codex"
    mine = edits.get(row["run_id"], [])
    parent = by_id.get(row["parent_run"])
    found = {
        "id": ids[row["agent_id"]],
        "run_id": row["run_id"],
        "tool": row["tool"],
        "kind": row["kind"],
        "type": type_of(row),
        "task": task_of(db, row),
        "project": row["project"],
        "worktree": (textclean.folder_name(row["worktree"]) if row["worktree"] else None),
        "parent": ids[parent["agent_id"]] if parent else None,
        "children": [ids[c["agent_id"]] for c in kids.get(row["run_id"], [])],
        "outside_children": row["outside_children"],
        "depth": row["depth"] if row["kind"] == "subagent" else 0,
        "state": state,
        "reason": reason,
        "estimate": estimate,
        "marked": False,
        "reasons": [],
        "started_at": utc_text(parse_time(row["started_at"]) or now),
        "ended_at": ended,
        "last_active_at": utc_text(last_moment)
        if (last_moment := parse_time(row["last_at"]))
        else None,
        "duration_ms": length,
        "active_ms": active,
        "span_ms": span,
        "edits": unknown_part("count", "pending", "failed", "files", "outside")
        if codex
        else edit_part(mine),
        "changes": unknown_part("reason", "uncommitted", "later_commits", "files_touched")
        if codex
        else {
            "known": True,
            "reason": None,
            "uncommitted": [],
            "later_commits": [],
            "files_touched": 0,
        },
        "recorded_commits": None if codex else [],
        "tests": unknown_part("state", "passed_at", "run_at", "docs_edits")
        if codex
        else test_part(db, row, mine),
        "tokens": _tokens(row),
    }
    return found


def _tokens(row: sqlite3.Row) -> dict:
    if row["tokens"] is None:
        return unknown_part("total", "source")
    return {"known": True, "total": row["tokens"], "source": row["token_source"]}


def git_facts(db, rows: list, entries: dict, edits: dict, now: datetime) -> None:
    """Ask git once per distinct worktree, and put the answers on each run's entry. Each run's own
    edit times decide which later commits count."""
    groups: dict[str, list] = {}
    for row in rows:
        if row["tool"] != "codex" and (own_edits(edits, row) or recorded(db, row)):
            groups.setdefault(row["worktree"], []).append(row)
    for worktree, members in groups.items():
        times = [parse_time(r["at"]) for m in members for r in own_edits(edits, m)]
        tree = agentgit.Tree(worktree, min((t for t in times if t), default=now))
        for row in members:
            put_git(entries[row["run_id"]], tree, own_edits(edits, row), recorded(db, row))


def own_edits(edits: dict, row) -> list:
    return [r for r in edits.get(row["run_id"], []) if r["result_state"] == "ok" and r["path"]]


def recorded(db, row) -> list[str]:
    return [
        c["sha"]
        for c in db.execute(
            "SELECT sha FROM agent_commits WHERE run_id = ? ORDER BY at, sha", (row["run_id"],)
        )
    ]


def put_git(entry: dict, tree, mine: list, shas: list[str]) -> None:
    last: dict[str, float] = {}
    for r in mine:
        last[r["path"]] = max(last.get(r["path"], 0), known_time(r["at"]).timestamp())
    if mine:
        entry["changes"] = agentgit.changes(tree, last)
    known = tree.exist(shas)
    entry["recorded_commits"] = [{"sha": s, "in_git": known[s]} for s in shas]


def mark(entry: dict, now: datetime) -> None:
    """The two recorded facts that give a run a mark."""
    ended = parse_time(entry["ended_at"] or "") if entry["state"] == "failed" else None
    reasons = []
    if entry["state"] == "failed" and ended and now - ended <= RECENT_FAILURE:
        reasons.append("failed_recently")
    if entry["changes"]["uncommitted"]:
        reasons.append("uncommitted")
    entry["reasons"], entry["marked"] = reasons, bool(reasons)


def rank(entry: dict) -> tuple:
    """Marked runs first (a recent failure before uncommitted files), then running ones, then the
    rest; the newest start first within each."""
    if "failed_recently" in entry["reasons"]:
        first = 0
    elif entry["marked"]:
        first = 1
    else:
        first = 2 if entry["state"] == "running" else 3
    return first, [-ord(char) for char in entry["started_at"]]


def nested(rows: dict, shown: dict, entry: dict) -> bool:
    """Whether a run is drawn under its parent: only a subagent's children are."""
    parent = rows.get(rows[entry["run_id"]]["parent_run"])
    return parent is not None and parent["kind"] == "subagent" and parent["run_id"] in shown


def ordered(entries: list[dict], kids: dict, rows: dict) -> list[tuple[dict, int]]:
    """Depth first with each entry's nesting level: a subagent's children follow it by start time.
    A main session stands on its own, so its subagents are top-level rows."""
    by_id = {e["run_id"]: e for e in entries}
    roots = [e for e in entries if not nested(rows, by_id, e)]
    out: list[tuple[dict, int]] = []

    def walk(entry, level):
        out.append((entry, level))
        for child in kids.get(entry["run_id"], []):
            if child["run_id"] in by_id and entry["kind"] == "subagent":
                walk(by_id[child["run_id"]], level + 1)

    for root in sorted(roots, key=rank):
        walk(root, 0)
    return out


def collect(
    db, names: dict, project: str | None, since: datetime, now: datetime, only=None
) -> Listing:
    """The runs active since a moment, nested and ordered, with git asked for each worktree."""
    rows = stored_runs(db)
    ids = short_ids(sorted({r["agent_id"] for r in rows if r["agent_id"]}))
    by_id = {r["run_id"]: r for r in rows}
    kids: dict[str, list] = {}
    for row in rows:
        if row["parent_run"] in by_id:
            kids.setdefault(row["parent_run"], []).append(row)
    floor = utc_text(since)
    picked = [
        r
        for r in rows
        if (only is None and written(r) >= floor and (project is None or r["project"] == project))
        or (only is not None and r["agent_id"] == only)
    ]
    edits = edits_of(db, [r["run_id"] for r in picked])
    entries = {r["run_id"]: entry_of(db, r, ids, by_id, kids, now, edits) for r in picked}
    git_facts(db, picked, entries, edits, now)
    for entry in entries.values():
        entry["project"] = names.get(entry["project"], "")
        mark(entry, now)
    shape = Listing(
        since.date().isoformat(),
        utc_text(now),
        "project" if project else "everywhere",
        names.get(project) if project else None,
    )
    walked = ordered(list(entries.values()), kids, by_id)
    shape.runs = [entry for entry, _ in walked]
    shape.levels = {entry["run_id"]: level for entry, level in walked}
    shape.outside = sum(r["outside_children"] for r in picked)
    shape.rows = by_id
    shape.rereading = any(not_reread(entry) for entry in shape.runs) and rereading(db)
    return shape


def not_reread(entry: dict) -> bool:
    """A Claude Code subagent run whose turns were never read, so its time is its span."""
    return entry["tool"] == "claude" and entry["kind"] == "subagent" and entry["active_ms"] is None


def rereading(db) -> bool:
    """Whether an update still owes subagent files a read from their first byte: until it is done,
    a run not read again yet shows the time it showed before, idle gaps included."""
    from tabstop.store.migrations import relist_owed
    from tabstop.store.paths import is_subagent_file

    return relist_owed(db) or any(
        is_subagent_file(Path(path)) for (path,) in db.execute("SELECT path FROM agent_replay")
    )


def project_tests_after(db, row: sqlite3.Row, edited_at: str | None) -> tuple[str, str] | None:
    """The project's newest passing run, when it came after this run's last successful edit. A run
    with no edit has nothing for a later pass to cover, so it gets none."""
    if not edited_at:
        return None
    testruns.allow_folders(db)
    found = db.execute(
        f"SELECT at, agent FROM test_runs WHERE project = ? AND hidden = 0 AND {testruns.ALLOWED} "
        "AND result IN (?,?) AND agent != ? ORDER BY at DESC, id DESC LIMIT 1",
        (row["project"], *PASSED, row["agent_id"]),
    ).fetchone()
    after = parse_time(found["at"]) if found else None
    last = parse_time(edited_at) if edited_at else None
    if not found or not after or (last and after < last):
        return None
    return found["at"], found["agent"]


def matching(db, word: str) -> list[sqlite3.Row]:
    """The visible runs whose agent id ends with these characters."""
    return [r for r in stored_runs(db) if r["agent_id"].endswith(word)]

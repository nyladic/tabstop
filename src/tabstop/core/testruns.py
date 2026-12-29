"""Test runs: how they are kept in the store and read back for display."""

import json
import sqlite3
from datetime import timezone

from tabstop.core import factbook, isotime, textclean
from tabstop.core.clock import clock  # noqa: F401 -- re-exported for the renderers
from tabstop.core.projects import ensure_allowed, is_ignored, is_throwaway, project_id
from tabstop.core.testparse import (
    SHOWN,
    display_command,
    failed_names,
    judge,
)

ALLOWED = factbook.ALLOWED
SUMMARY_SQL = (
    "SELECT command, result, at, id, rn_all, rn_res, n, r FROM ("
    "SELECT command, result, at, id, "
    "ROW_NUMBER() OVER (PARTITION BY command ORDER BY at DESC, id DESC) AS rn_all, "
    "ROW_NUMBER() OVER (PARTITION BY command, result != 'unclear' "
    "ORDER BY at DESC, id DESC) AS rn_res, "
    "COUNT(*) OVER (PARTITION BY command) AS n, "
    "SUM(result != 'unclear') OVER (PARTITION BY command) AS r "
    f"FROM test_runs WHERE project = ? AND {factbook.visible()}) "
    "WHERE rn_all = 1 OR (rn_res = 1 AND result != 'unclear')"
)


def skipped(event_ref: str, cwd: str, root: str, erased: set, ignored: list, scope) -> bool:
    """Whether a call was erased, ran in an ignored or throwaway folder, or outside the scope."""
    if (
        event_ref in erased
        or is_ignored(cwd, ignored)
        or is_ignored(root, ignored)
        or is_throwaway(cwd)
    ):
        return True
    return scope is not None and not scope.allows(cwd, root)


def _park(db: sqlite3.Connection, session: str, source: str, call, agent: str) -> None:
    if db.execute("SELECT 1 FROM test_runs WHERE ref = ?", (call.ref,)).fetchone():
        db.execute("UPDATE test_runs SET agent = ? WHERE ref = ? AND agent = ''", (agent, call.ref))
        db.execute(  # its transcript was written again, see ingest.unplace
            "UPDATE test_runs SET call_byte = ? WHERE ref = ? AND call_byte < 0",
            (call.byte, call.ref),
        )
        return
    db.execute(
        "INSERT OR IGNORE INTO pending_tests "
        "(ref, session, event_ref, at, command, runner, alone, marker, cwd, root, source, "
        "call_byte, agent) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            call.ref,
            session,
            call.event_ref,
            call.at,
            call.command,
            call.runner,
            int(call.alone),
            int(call.marker),
            call.cwd,
            call.root,
            source,
            call.byte,
            agent,
        ),
    )
    db.execute(
        "UPDATE pending_tests SET call_byte = ? WHERE ref = ? AND call_byte < 0",
        (call.byte, call.ref),
    )


def _settle(db: sqlite3.Connection, row: sqlite3.Row, found, stamp) -> None:
    """Record the verdict of a parked call whose result arrived."""
    verdict = judge(
        {"runner": row["runner"], "alone": row["alone"], "marker": row["marker"]},
        found.is_error,
        found.text,
    )
    project = project_id(row["root"])
    if row["root"]:
        db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            (row["root"], project),
        )
    if stamp is not None:
        number = stamp.next(row["cwd"])  # the folder is entered with the batch's folders
    else:  # one run outside a batch: take the next number and enter the folder here
        db.execute("UPDATE meta SET value = value + 1 WHERE key = 'seq'")
        number = db.execute("SELECT value FROM meta WHERE key = 'seq'").fetchone()[0]
        db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (row["cwd"],))
    db.execute(
        "INSERT OR IGNORE INTO test_runs "
        "(project, session, ref, event_ref, at, command, result, source, cwd, root, seq, "
        "changed_seq, call_byte, agent, failed_tests) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            project,
            row["session"],
            row["ref"],
            row["event_ref"],
            row["at"],
            row["command"],
            verdict,
            row["source"],
            row["cwd"],
            row["root"],
            number,
            number,
            row["call_byte"],
            row["agent"],
            names_of(verdict, found.text),
        ),
    )


def names_of(verdict: str, output: str) -> str | None:
    """The failing test names of a failed run as stored JSON, None for any other result."""
    return json.dumps(failed_names(output)) if verdict.endswith("failed") else None


def fill_names(db: sqlite3.Connection, found) -> None:
    """Give a failed run stored before its names were kept the names its output shows."""
    db.execute(
        "UPDATE test_runs SET failed_tests = ? WHERE ref = ? AND failed_tests IS NULL "
        "AND result LIKE '%failed'",
        (json.dumps(failed_names(found.text)), found.ref),
    )


def keep(
    db: sqlite3.Connection,
    session: str,
    source: str,
    scan,
    erased: set[str],
    ignored: list[str],
    scope=None,
    stamp=None,
    parents=None,
    agent: str = "",
) -> None:
    """Inside the caller's transaction: park each new call, then settle every call a result in this
    scan answers.

    A call whose result is not in yet stays in pending_tests for a later batch. A call that ran
    outside the scope is neither parked nor settled.
    """
    # A batch passes only its own refs' erased parents.
    erased = erased | (parent_events(db) if parents is None else parents)
    for call in scan.calls:
        if not skipped(call.event_ref, call.cwd, call.root, erased, ignored, scope):
            _park(db, session, source, call, agent)
    for found in scan.results:
        row = db.execute("SELECT * FROM pending_tests WHERE ref = ?", (found.ref,)).fetchone()
        if not row:
            fill_names(db, found)
            continue
        db.execute("DELETE FROM pending_tests WHERE ref = ?", (found.ref,))
        if not skipped(row["event_ref"], row["cwd"], row["root"], erased, ignored, scope):
            _settle(db, row, found, stamp)


def parent_events(
    db: sqlite3.Connection,
    erased: set[str] | frozenset[str] = frozenset(),  # noqa: ARG001 -- callers pass it; the query needs no filter
) -> set[str]:
    """The entries that carry the notes erased.

    Erasing a note erases the runs on its own entry, so a re-read or repair keeps them gone.

    A run recorded on a separate line from the reply or note is not linked to it and stays.
    """
    return {
        row[0]
        for row in db.execute(
            "SELECT DISTINCT event_ref FROM note_rows "
            "WHERE ref IN (SELECT ref FROM actions WHERE action = 'erase')"
        )
    }


def allow_folders(db: sqlite3.Connection) -> None:
    """Load the folders the scope admits right now, for the queries below to join.

    Ignored folders are not among them. Inside a snapshot, it is the snapshot's own set.
    """
    ensure_allowed(db, [row[0] for row in db.execute("SELECT path FROM read_scope")])


def recent(db: sqlite3.Connection, project: str, most: int = SHOWN) -> list[dict]:
    allow_folders(db)
    rows = db.execute(
        f"SELECT at, result, command FROM test_runs WHERE project = ? AND {factbook.visible()} "
        "ORDER BY at DESC, id DESC LIMIT ?",
        (project, most),
    )
    return [{"at": row["at"], "result": row["result"], "command": row["command"]} for row in rows]


# by the instant, since the stored text of two times does not sort as the times do
LATEST_SQL = (
    "SELECT ref, at, result, command FROM test_runs INDEXED BY tests_time_id "
    f"WHERE project = ? AND {factbook.visible()} ORDER BY julianday(at) DESC, id DESC LIMIT 1"
)


def latest(db: sqlite3.Connection, project: str) -> dict | None:
    """The newest run a project shows, its command only as a person reads it, masked whole."""
    allow_folders(db)
    row = db.execute(LATEST_SQL, (project,)).fetchone()
    if row is None:
        return None
    shown = textclean.clean(display_command(row["command"]), "COMMAND")
    return {"ref": row["ref"], "at": row["at"], "result": row["result"], "shown": shown}


def history(db: sqlite3.Connection, project: str) -> list[dict]:
    """Every run a project shows, newest first, with its command as a person reads it."""
    allow_folders(db)
    rows = db.execute(
        f"SELECT at, result, command FROM test_runs WHERE project = ? AND {factbook.visible()} "
        "ORDER BY at DESC, id DESC",
        (project,),
    )
    return [
        {
            "at": row["at"],
            "result": row["result"],
            "command": row["command"],
            "shown": textclean.clean(display_command(row["command"]), "COMMAND"),
        }
        for row in rows
    ]


def has_result(run: dict) -> bool:
    """Whether a run came to passed or failed; an unclear run says nothing about the tests."""
    return run["result"] != "unclear"


def headline(runs: list[dict]) -> dict | None:
    """The overview's one test fact, or None.

    It is the newest result of the command run most often (the newer one on a tie).
    """
    counts: dict[str, int] = {}
    for run in runs:
        counts[run["shown"]] = counts.get(run["shown"], 0) + 1
    if not counts:
        return None
    best = max(counts.values())
    top = next(run["shown"] for run in runs if counts[run["shown"]] == best)
    return next((run for run in runs if run["shown"] == top and has_result(run)), None)


def history_summary(db: sqlite3.Connection, project: str) -> dict:
    """What the overview and status need of a project's test history, from SQL aggregates.

    `latest` is the newest run with a result of each displayed command, newest first, `headline`
    is `headline`, and the counts are every run and every run with a result.
    Grouping is by the displayed, normalized command, so two spellings of one command are one.
    """
    allow_folders(db)
    rows = db.execute(SUMMARY_SQL, (project,)).fetchall()
    total = results = 0
    counts: dict[str, int] = {}
    newest: dict[str, tuple] = {}  # displayed command -> key of its newest run of any result
    for row in rows:
        if row["rn_all"] == 1:
            shown = display_command(row["command"])
            total, results = total + row["n"], results + row["r"]
            counts[shown] = counts.get(shown, 0) + row["n"]
            newest[shown] = max(newest.get(shown, ("", 0)), (row["at"], row["id"]))
    latest = _latest_with_result(rows)
    runs = [item[2] for item in sorted(latest.values(), key=lambda item: item[:2], reverse=True)]
    head = _most_run(counts, newest, latest)
    return {"latest": runs, "total": total, "results": results, "headline": head}


def _latest_with_result(rows: list) -> dict[str, tuple]:
    """Displayed command -> (at, id, run) of its newest run with a result."""
    latest: dict[str, tuple] = {}
    for row in rows:
        if row["result"] == "unclear" or row["rn_res"] != 1:
            continue
        shown = display_command(row["command"])
        key = (row["at"], row["id"])
        if shown not in latest or key > latest[shown][:2]:
            run = {
                "at": row["at"],
                "result": row["result"],
                "command": row["command"],
                "shown": shown,
            }
            latest[shown] = (*key, run)
    return latest


def _most_run(counts: dict, newest: dict, latest: dict) -> dict | None:
    """The newest result of the command run most often, the newer command on a tie."""
    if not counts:
        return None
    best = max(counts.values())
    top = max((shown for shown in counts if counts[shown] == best), key=lambda shown: newest[shown])
    return latest[top][2] if top in latest else None


def count(db: sqlite3.Connection, project: str) -> int:
    """How many test runs a project shows in all, of which `recent` returns the newest few."""
    allow_folders(db)
    return db.execute(
        f"SELECT COUNT(*) FROM test_runs WHERE project = ? AND {factbook.visible()}",
        (project,),
    ).fetchone()[0]


def utc(moment: str) -> str:
    return isotime.parse(moment).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

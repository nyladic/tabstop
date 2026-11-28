"""`tabstop` with no project: every project and where it stands."""

import shlex
import sqlite3
import time
from datetime import datetime

from tabstop.core import proof, textclean
from tabstop.core.projects import EVERYTHING, is_throwaway
from tabstop.core.view import active_projects, view
from tabstop.core.viewtypes import View
from tabstop.store.refs import last_typed, script_projects

from .facts import is_active, needs_you, problem_text, proof_item
from .git import LAST_COMMIT_BUDGET, last_commit_of
from .grid import MAX_WIDTH, Grid, blocks, name_column, point, project_name, title, wrapped
from .notes import current_findings, last_active, latest_states, session_ends
from .testview import proof_data
from .text import (
    MONTHS,
    counted,
    day_word,
    from_init,
    plain,
    printable,
    said,
    state_label,
    whole,
)

MAX_OVERVIEW = 15
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
JSON_KEYS = (
    "project",
    "last_active",
    "state",
    "problem_count",
    "from_init",
    "last_commit",
)
INSTALLED_NOTHING = (
    "Nothing recorded yet. Notes appear after your first AI session in an installed "
    "folder (see tabstop folders)."
)
NOTHING = "Nothing recorded yet. To turn Tabstop on in a folder, run tabstop install <folder>."


def _some_folder_on(db) -> bool:
    """True when Tabstop is on for at least one named folder, not only for everything."""
    return bool(db.execute("SELECT 1 FROM read_scope WHERE path != ?", (EVERYTHING,)).fetchone())


def _entry(db, seen, project, notes, mine, now, by_script) -> dict:
    latest = latest_states(notes, session_ends(db, project), now)
    last = last_active(db, project)
    where = (
        whole(printable(said(latest[0].text, latest[0].session))) if latest else "nothing noted yet"
    )
    found = proof.read(db, project)
    return {
        "problems": [problem_text(f) for f in mine],
        "project": seen.names[project],
        "last_active": last or None,
        "state": where,
        "from_init": bool(latest) and from_init(latest[0].text, latest[0].session),
        "problem_count": len(mine),
        "noted": bool(notes),
        "temporary": is_throwaway(seen.roots[project]),
        "scripts": project in by_script,
        "key": project,
        "when": latest[0].at if latest else last or "",
        "empty": not latest and not mine and found.state == "none",
        "needs": needs_you(db, project, now, found),
        "active": is_active(last, now),
        "stopped": bool(latest),
        "last_commit": None,
    }


def _by_project(items: list) -> dict[str, list]:
    grouped: dict[str, list] = {}
    for item in items:
        grouped.setdefault(item.project, []).append(item)
    return grouped


def overview_entries(
    db: sqlite3.Connection,
    seen: View,
    now: datetime,
    most: int | None = None,
    temporary: bool = False,
) -> tuple[list[dict], int]:
    """Give every project and where it stands, newest first, with what the screen needs.

    That is whether it has notes, whether it lives in a temporary folder, and how many days since
    it was used. Also how many older projects `most` left out.
    """
    statuses, findings = seen.statuses, current_findings(seen.findings, now)
    noted = {n.project for n in statuses} | {f.project for f in findings}
    active = [
        project
        for project in active_projects(db, seen, temporary)
        if project in noted or last_typed(db, project)
    ]
    by_script = script_projects(db)
    grouped_notes = _by_project(statuses)  # grouped once, not filtered for every project
    grouped_findings = _by_project(findings)
    entries = [
        _entry(
            db,
            seen,
            project,
            grouped_notes.get(project, []),
            grouped_findings.get(project, []),
            now,
            by_script,
        )
        for project in active[:most]
    ]
    return entries, max(len(active) - len(entries), 0)


def attach_commits(db: sqlite3.Connection, seen: View, entries: list[dict]) -> None:
    """Give each project with no stopped note its last commit, within one budget for them all.

    Only a root the snapshot authorized is asked; anything git cannot answer whole leaves None.
    """
    deadline = time.monotonic() + LAST_COMMIT_BUDGET
    for entry in entries:
        root = seen.roots.get(entry["key"], "")
        if entry["stopped"] or not root or time.monotonic() >= deadline:
            continue
        entry["last_commit"] = last_commit_of(db, root, deadline)


def overview_rows(
    db: sqlite3.Connection,
    seen: View,
    now: datetime,
    most: int = MAX_OVERVIEW,
    everything: bool = False,
) -> tuple[list[dict], int, int]:
    """Give the rows for --json, how many projects are left out, and how many have no notes.

    The same projects in the same order as the text overview: it shares `_split_entries`.
    """
    entries, _ = overview_entries(db, seen, now, None, temporary=True)
    hidden, listed, capped = _split_entries(entries, most, everything)
    attach_commits(db, seen, listed)
    return (
        [
            {**{key: entry[key] for key in JSON_KEYS}, "proof": proof_data(db, entry["key"])}
            for entry in listed
        ],
        len(hidden) + len(capped),
        sum(not entry["noted"] for entry in listed),
    )


def _facts(entries: list[dict], shown_: list[dict], day) -> list[str]:
    needs = sum(entry["needs"] for entry in shown_)
    facts = [f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}"]
    facts.append(counted(len(entries), "project"))
    if needs:
        facts.append(f"{needs} need{'' if needs > 1 else 's'} you")
    return facts


def _block(grid: Grid, db, entry: dict, name: str, today) -> list[str]:
    if commit := entry["last_commit"]:
        items = [
            (
                "last commit",
                point(textclean.clean(commit["subject"], "COMMIT")),
                commit["sha"],
                day_word(commit["at"], today),
            )
        ]
    elif entry["stopped"]:
        label = state_label(entry["when"], today)
        items = [(label, point(entry["state"]), "", day_word(entry["when"], today))]
    else:
        items = [("stopped at", entry["state"], "", day_word(entry["when"], today))]
    row = proof_item(db, entry["key"])
    if row and (entry["active"] or row[0] != "!"):  # a quiet project's old warning waits in status
        items.append(row)
    return grid.block(name, items)


def _split_entries(entries: list[dict], most: int, everything: bool) -> tuple[list, list, list]:
    """Split projects into those left behind --all, those shown, and those past the cap."""
    if everything:
        return [], [e for e in entries if e["needs"]] + [e for e in entries if not e["needs"]], []
    hidden = [e for e in entries if e["temporary"] or e["empty"] or e["scripts"]]
    shown_ = [entry for entry in entries if entry not in hidden]
    shown_ = [e for e in shown_ if e["needs"]] + [e for e in shown_ if not e["needs"]]
    return hidden, shown_[:most], shown_[most:]


def overview(
    db: sqlite3.Connection,
    now: datetime,
    most: int = MAX_OVERVIEW,
    style=plain,
    width: int | None = None,
    everything: bool = False,
) -> str:
    """Show every project and where it stands, one block each, so nobody has to ask an AI.

    Projects that need you come first. Test folders and projects with nothing to show wait behind
    --all.
    """
    seen = view(db, now)
    entries, _ = overview_entries(db, seen, now, None, temporary=True)
    if not entries:
        return INSTALLED_NOTHING if _some_folder_on(db) else NOTHING
    width = width or MAX_WIDTH
    hidden, listed, capped = _split_entries(entries, most, everything)
    attach_commits(db, seen, listed)
    column = name_column([e["project"] for e in listed], width)
    grid, day = Grid(width, column, style), now.astimezone().date()
    groups = [
        _block(grid, db, entry, project_name(entry["project"], column), day) for entry in listed
    ]
    fold = hidden + capped
    if fold:
        groups.append(wrapped(f"and {len(fold)} more in tabstop --all", width))
    groups.append(
        wrapped(f"Next, run tabstop status {shlex.quote(printable(listed[0]['project']))}.", width)
        if listed
        else wrapped("Next, run tabstop --all.", width)
    )
    top = title("overview", _facts(entries, listed, day), width, style)
    return "\n".join(blocks(top, *groups))

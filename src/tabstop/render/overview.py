"""`tabstop` with no project: every project and where it stands."""

import sqlite3
import time
from datetime import datetime

from tabstop.core import agentproof, proof, textclean
from tabstop.core.projects import EVERYTHING, is_throwaway
from tabstop.core.view import active_projects, view
from tabstop.core.viewtypes import View
from tabstop.store.refs import last_typed, script_projects

from . import todo
from .facts import is_active, needs_you, problem_text, verdict
from .git import LAST_COMMIT_BUDGET, last_commit_of
from .notes import current_findings, last_active, latest_states, session_ends
from .prose import Doc, Fact, Point, with_stop
from .testview import proof_data
from .text import (
    MONTHS,
    counted,
    day_word,
    from_init,
    plain,
    printable,
    said,
    whole,
)

DEFAULT_WIDTH = 80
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


def _open_count(items, now) -> str:
    recent, older = todo.split(items, now)
    return todo.count_line(len(recent), len(older))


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
    rows = [
        {**{key: entry[key] for key in JSON_KEYS}, "proof": proof_data(db, entry["key"])}
        for entry in listed
    ]
    # a folder that is on and holds only to-do items is listed as the text overview lists it
    only, left = _only_listed(db, seen, entries, listed, most, everything)
    rows += [
        {
            "project": name,
            "last_active": None,
            "state": "nothing noted yet",
            "problem_count": 0,
            "from_init": False,
            "last_commit": None,
            "proof": proof_data(db, key),
        }
        for key, name, _ in only
    ]
    return (
        rows,
        len(hidden) + len(capped) + left,
        sum(not entry["noted"] for entry in listed) + len(only),
    )


def _only_listed(db, seen, entries, listed, most: int, everything: bool) -> tuple[list, int]:
    """The folders that hold only to-do items and fit the overview, and how many are left out.
    They follow the rules of every other project: test folders wait behind --all, and the list
    stops at the cap together with the projects that have notes."""
    only = todo.only_todos(db, {e["key"] for e in entries}, everything, seen.roots)
    if everything:
        return only, 0
    room = max(0, most - len(listed))
    return only[:room], len(only) - room if len(only) > room else 0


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
    """Show every project and where it stands, one point each, so nobody has to ask an AI.

    Projects that need you are listed again under "Needs you", last. Test folders and projects
    with nothing to show wait behind --all.
    """
    seen = view(db, now)
    entries, _ = overview_entries(db, seen, now, None, temporary=True)
    everyone = todo.only_todos(
        db, {e["key"] for e in entries}, True, seen.roots
    )  # folders with to-dos alone
    if not entries and not everyone:
        return INSTALLED_NOTHING if _some_folder_on(db) else NOTHING
    hidden, listed, capped = _split_entries(entries, most, everything)
    only, left = _only_listed(db, seen, entries, listed, most, everything)
    attach_commits(db, seen, listed)
    day = now.astimezone().date()
    today = day
    doc = Doc(width or DEFAULT_WIDTH, style)
    needing = sum(entry["needs"] for entry in listed)
    count = str(len(entries) + len(everyone))
    facts = [Fact("date", f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}")]
    if needing:
        word = "needs" if needing == 1 else "need"
        facts.append(
            Fact("projects", f"{count}, and {needing} {word} you", red=f"{needing} {word} you")
        )
    else:
        facts.append(Fact("projects", count))
    doc.header("Tabstop", facts)
    order = {id(entry): number for number, entry in enumerate(entries)}
    points = [_point(db, entry, today, now) for entry in sorted(listed, key=lambda e: order[id(e)])]
    points += [
        Point(
            f"{printable(name)} has no session notes yet.",
            facts=[Fact("to do", _open_count(i, now))],
        )
        for _, name, i in only
    ]
    doc.section("Where each project stopped", points)
    needs = []
    for entry in listed:
        if entry["needs"]:
            red, line = verdict(proof.read(db, entry["key"]))
            needs.append(Point(line, head=printable(entry["project"]), red=red))
    doc.section("Needs you", needs, needs=True)
    hints = []
    fold = len(hidden) + len(capped) + left
    if fold:
        hints.append(f"{counted(fold, 'more project')} with tabstop --all.")
    if any(agentproof.disclose(db, e["key"], proof.read(db, e["key"])) for e in listed):
        hints.append("Edits made by subagents are not counted here.")
    if not listed:
        hints.append("Next, run tabstop --all.")
    else:
        hints.append("See one project with tabstop status <name>.")
    doc.hint(*hints)
    return doc.render()


def _point(db: sqlite3.Connection, entry: dict, today, now: datetime) -> Point:
    """One project's point: its name and day, then where it stopped in the note's own words, and
    the count of its open to-dos when it has any."""
    point = _stopped(entry, today)
    if row := todo.overview_row(db, entry["key"], now):
        point.facts.append(Fact(*row))
    return point


def _stopped(entry: dict, today) -> Point:
    name = printable(entry["project"])
    if commit := entry["last_commit"]:
        subject = textclean.clean(commit["subject"], "COMMIT")
        text = f"Nothing noted yet. The last commit is {commit['sha']}, {with_stop(subject)}"
        return Point(text, head=name, head_tail=day_word(commit["at"], today))
    when = day_word(entry["when"], today) if entry["when"] else ""
    text = with_stop(entry["state"]) if entry["stopped"] else "Nothing noted yet."
    return Point(text, head=name, head_tail=when)

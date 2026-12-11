"""Pick the notes and problems a screen shows, and say each one as a line."""

import sqlite3
from datetime import datetime, timedelta

from tabstop.core.view import resolve, view
from tabstop.core.viewtypes import Finding, Status, View, parse_time

from .text import from_init, local_day, note_text

ACTIVE_WITHIN = timedelta(hours=24)
MAX_STATES = 3
TRAIL = 4  # the now notes the short status shows
PROBLEM_DAYS = 7
BODY_TYPES = ("rule", "decided")
TYPE_NAMES = {
    "decided": "Decision",
    "state": "Status",
    "rule": "Rule",
}
# Problems Tabstop records about itself, which it fixes or already handled and which leave the
# reader nothing to do. Screens that count, colour or list problems leave these out;
# `tabstop status <project> --all` and --json still show them.
#   rewritten         a transcript changed under the reader, which reads it again from the start
#   changed-text      a message was rewritten in its transcript; the first text stands
#   session-mismatch  the hook named another session; the transcript's file name is the identity
TYPE_WORDS = {
    "state": "now",
    "decided": "decided",
    "rule": "rule",
}


def type_word(note: Status) -> str:
    """The tag word a note is written with, so an agent reading it knows its kind."""
    return TYPE_WORDS[note.type]


HOUSEKEEPING = ("rewritten", "changed-text", "session-mismatch")


def older_line(notes: list[Status]) -> str:
    """One sentence about notes filed before 0.6, which looked only at where a session started."""
    count = sum(
        "legacy" in n.labels and n.status == "standing" and n.type in TYPE_NAMES for n in notes
    )
    if not count:
        return ""
    many = f"{count} notes are" if count > 1 else "1 note is"
    return f"{many} filed as before 0.6. See tabstop attribution preview."


def standing(notes: list[Status], note_type: str, unique: bool = True) -> list[Status]:
    """Return a type's standing notes, oldest first, repeated text once (its newest) if `unique`."""
    kept = [n for n in notes if n.type == note_type and n.status == "standing"]
    if not unique:
        return kept
    newest = {n.text: n for n in kept}
    return [n for n in kept if newest[n.text] is n]


def session_ends(db: sqlite3.Connection, project: str) -> dict[str, str]:
    """Return when each session last did anything in a project."""
    rows = db.execute(
        "SELECT session, MAX(at) AS last FROM events WHERE project = ? "
        "AND cwd IN (SELECT cwd FROM allowed_folders) GROUP BY session",
        (project,),
    )
    return {row["session"]: row["last"] for row in rows}


def last_active(db: sqlite3.Connection, project: str) -> str:
    """Return when anything last happened in a project, or an empty string."""
    return (
        db.execute(
            "SELECT MAX(at) FROM events WHERE project = ? AND cwd IN "
            "(SELECT cwd FROM allowed_folders)",
            (project,),
        ).fetchone()[0]
        or ""
    )


def latest_states(notes: list[Status], ends: dict[str, str], now: datetime) -> list[Status]:
    """Return each recent session's latest state, dropping sessions that ended before the newest."""
    latest: dict[str, Status] = {}
    for note in notes:
        if note.type == "state" and note.status == "standing":
            latest[note.session] = note
    ordered = sorted(latest.values(), key=lambda n: n.at, reverse=True)
    if not ordered:
        return []
    newest = ordered[0].at
    current = [n for n in ordered if ends.get(n.session, n.at) >= newest]
    recent = [n for n in current if (at := parse_time(n.at)) and now - at <= ACTIVE_WITHIN]
    return (recent or current[:1])[:MAX_STATES]


def trail(notes: list[Status], now: datetime) -> tuple[list[Status], list[Status]]:
    """Return the progress trail and the other sessions' recent notes.

    The trail is the standing now notes of the session that noted last, newest first, from its
    newest 24 hours and at most TRAIL of them. The second list holds the notes other sessions wrote
    in the last 24 hours. A separate pick from latest_states, which the card and --json keep.
    """
    states = [n for n in notes if n.type == "state" and n.status == "standing"]
    ordered = states[::-1]  # the reducer's order is time, then position in the reply
    if not ordered:
        return [], []
    session = ordered[0].session
    mine = [n for n in ordered if n.session == session]
    edge = parse_time(mine[0].at)
    window = [n for n in mine if edge and (at := parse_time(n.at)) and edge - at <= ACTIVE_WITHIN]
    shown = (window or mine[:1])[:TRAIL]
    other = [
        n
        for n in ordered
        if n.session != session and (at := parse_time(n.at)) and now - at <= ACTIVE_WITHIN
    ]
    return shown, other


def real_problems(findings: list[Finding]) -> list[Finding]:
    """Return the findings a person can act on: everything but Tabstop's own housekeeping."""
    return [finding for finding in findings if finding.kind not in HOUSEKEEPING]


def current_findings(findings: list[Finding], now: datetime) -> list[Finding]:
    """Leave out warnings about a past reply after a week, because nothing can clear them."""
    cutoff = now - timedelta(days=PROBLEM_DAYS)

    def stale(finding: Finding) -> bool:
        at = parse_time(finding.at)
        return at is not None and at < cutoff

    return [finding for finding in real_problems(findings) if not stale(finding)]


def note_data(note: Status, name: str) -> dict:
    """Give one note for --json: the text as stored, the day as the person's calendar has it."""
    data = {
        "id": note.ref,
        "type": note.type,
        "text": note_text(note.text, note.session),
        "day": local_day(note.at),
        "at": note.at,
        "project": name,
        "status": note.status,
        "from_init": from_init(note.text, note.session),
        "replacement_version": note.version,
        "labels": list(note.labels),
    }
    return data


def project_seen(db: sqlite3.Connection, project: str, now: datetime, ctx=None) -> tuple[View, str]:
    """Read the view of one project, from the caller's snapshot when it has one."""
    if ctx is not None:
        from tabstop.core.readdelta import project_view

        return project_view(ctx, project)
    seen = view(db, now)
    return seen, resolve(db, seen, project)[0]

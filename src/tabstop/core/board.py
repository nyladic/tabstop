"""Reduce gate evidence for one authorized snapshot, then clean one shared display model."""

from datetime import datetime, timedelta

from tabstop.core import textclean, view
from tabstop.core.viewtypes import parse_time
from tabstop.render import jsonfields
from tabstop.store import gates


def empty() -> dict:
    return {"board": 1, "gates": list(gates.GATES), "changes": []}


def model(db, now: datetime, with_all: bool) -> dict:
    seen = view.view(db, now)
    allowed = view.visible_roots(db, seen)
    changes: dict[tuple[str, str], list] = {}
    for event in gates.events(db):
        if event["project"] in allowed:
            changes.setdefault((event["project"], event["branch"]), []).append(event)
    rows = []
    for (project, branch), events in sorted(changes.items()):
        sha = current_sha(events)
        newest = {event["gate"]: event for event in events if event["sha"] == sha}
        completion = max(
            (event for name, event in newest.items() if name in ("merged", "released")),
            key=lambda event: event["id"],
            default=None,
        )
        if completion is not None and completion["state"] == "pass" and not with_all:
            at = parse_time(completion["at"])
            if at is not None and now - at > timedelta(days=7):
                continue
        notes = [
            note
            for note in seen.statuses
            if note.project == project
            and note.type == "state"
            and note.status == "standing"
            and note.ref in seen.authorized
        ]
        latest = max(notes, key=lambda note: (note.at, note.seq, note.ref), default=None)
        now_note = (
            None if latest is None else {"id": latest.ref, "text": latest.text, "at": latest.at}
        )
        rows.append(
            {
                "project": seen.names.get(project, project),
                "project_id": project,
                "branch": branch,
                "sha": sha,
                "now": now_note,
                "gates": [gate_data(name, newest.get(name)) for name in gates.GATES],
                "late": late_results(events, sha),
            }
        )
    return jsonfields.clean_document(
        "board", {"board": 1, "gates": list(gates.GATES), "changes": rows}
    )


def current_sha(events: list) -> str:
    """The sha of the newest event by id, so a branch rolled back to an older commit shows it."""
    return max(events, key=lambda event: event["id"])["sha"]


def late_results(events: list, sha: str) -> list:
    """Other shas with an event newer than the current sha's first event, newest first.

    They are shown as a note and never as a current gate result."""
    start = min(event["id"] for event in events if event["sha"] == sha)
    newest: dict[str, dict] = {}
    for event in events:
        if event["sha"] != sha and event["id"] > start:
            newest[event["sha"]] = event
    return [
        {"sha": event["sha"], "gate": event["gate"], "state": event["state"], "id": event["id"]}
        for event in sorted(newest.values(), key=lambda event: -event["id"])
    ]


def gate_data(name: str, event) -> dict:
    return {
        "gate": name,
        "state": event["state"] if event else None,
        "id": event["id"] if event else None,
        "at": event["at"] if event else None,
        "note": (event["note"] or None) if event else None,
        "link": (safe_link(event["link"]) or None) if event else None,
    }


def safe_link(raw: str) -> str:
    """A destination must survive cleaning unchanged and name an HTTPS authority."""
    if not raw or textclean.clean(raw, "LABEL") != raw or not raw.startswith("https://"):
        return ""
    authority = raw[8:].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if not authority or "@" in authority or any(char.isspace() for char in raw):
        return ""
    if any(char in raw for char in '<>"\\'):
        return ""
    return raw

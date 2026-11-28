"""Take the note lines a person forgot or erased out of the message text they were written in.

A note is a line at the end of an AI reply, so the reply's own text holds the line too. Every
reader of message text goes through here, so a forgotten note does not appear in a turn or a search
result, in text or in JSON.
"""

import sqlite3

from tabstop.core import notes
from tabstop.store import states


def hidden_refs(db: sqlite3.Connection) -> set[str]:
    return {
        ref for ref, state in states.action_states(db).items() if state.erased or not state.visible
    }


def stripped(db: sqlite3.Connection, row, hidden: set[str]) -> tuple[str, bool]:
    """The message's text without its forgotten or erased note lines, and whether any went."""
    text = row["text"]
    if not hidden or "tabstop" not in text:
        return text, False
    gone = {
        found["position"]
        for found in db.execute(
            "SELECT ref, position FROM note_rows WHERE session = ? AND event_ref = ?",
            (row["session"], row["ref"]),
        )
        if found["ref"] in hidden
    }
    if not gone:
        return text, False
    lines = text.rstrip().splitlines()
    first = notes.block_start(lines, notes.ATTEMPT)
    kept = [
        line for number, line in enumerate(lines) if number < first or number - first not in gone
    ]
    return "\n".join(kept).rstrip(), True


def without_forgotten(db: sqlite3.Connection, rows) -> list[dict]:
    """Each row as a dict with its text cleaned and `cut` saying whether a line was left out."""
    hidden = hidden_refs(db)
    found = []
    for row in rows:
        text, cut = stripped(db, row, hidden)
        found.append({**dict(row), "text": text, "cut": cut})
    return found

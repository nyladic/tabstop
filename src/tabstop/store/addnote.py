"""A status note recorded by command, through the same writer a session's notes use.

It is stored as a reply of its own session, so status, search, forget and erase treat it like any
note. Its session is named after who added it, and the rebuild keeps these sessions, since no
transcript holds them.
"""

import os
import sqlite3
from datetime import datetime

from tabstop.core.notes import note_ref
from tabstop.ingest.transcript import Event

from .ingest import store_event

PREFIX = "add-"
COLON = chr(58)  # the note line is syntax, not a sentence of ours
TAGS = {"now": "state", "decided": "decided", "rule": "rule"}


def session_of(who: str) -> str:
    return PREFIX + who.lower()


def record(
    db: sqlite3.Connection, root: str, note_type: str, text: str, who: str, now: datetime
) -> str:
    """Store one note for the project at `root` and return its ID."""
    ref = PREFIX + os.urandom(8).hex()
    event = Event(
        ref=ref,
        who="ai",
        how="reply",
        text=f"tabstop {note_type}{COLON} {text}",  # the line a session would end its reply with
        at=now.isoformat(),
        byte=0,
        cwd=root,
        root=root,
        turn=0,
    )
    store_event(db, session_of(who), event, set(), [])
    return note_ref(TAGS[note_type], ref, 0)

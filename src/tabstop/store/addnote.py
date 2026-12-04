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
from .transactions import writing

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
    session = session_of(who)
    # one session holds every addition by this author, so each gets a turn of its own: a turn is
    # what a reader shows together, and two projects must never share one
    with writing(db):  # the lookup and the insert are one transaction, so two adds never share
        turn = db.execute(
            "SELECT COALESCE(MAX(turn), 0) + 1 FROM event_rows WHERE session = ?", (session,)
        ).fetchone()[0]
        return _store(db, session, root, note_type, text, now, ref, turn)


def _store(db, session, root, note_type, text, now, ref, turn) -> str:
    event = Event(
        ref=ref,
        who="ai",
        how="reply",
        text=f"tabstop {note_type}{COLON} {text}",  # the line a session would end its reply with
        at=now.isoformat(),
        byte=0,
        cwd=root,
        root=root,
        turn=turn,
    )
    store_event(db, session, event, set(), [])
    return note_ref(TAGS[note_type], ref, 0)

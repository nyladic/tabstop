"""Record what the user does to a note or message: forget, unforget and erase."""

import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone

from . import checkpoint
from .errors import UnknownRef
from .meta import next_seq
from .paths import runs_module
from .refs import check_ref
from .states import ActionState, action_states
from .transactions import writing


def drop_reports(db: sqlite3.Connection, refs: set[str]) -> None:
    """Delete every saved report that read any turn holding these refs, known from live rows or from
    what reports saved.
    """
    turns = set()
    for ref in refs:
        turns |= {
            (row["session"], row["turn"])
            for row in db.execute(
                "SELECT session, turn FROM event_rows WHERE ref = ? UNION "
                "SELECT session, turn FROM report_deps WHERE kind != 'folder' AND (value = ? OR "
                "event = ?)",
                (ref, ref, ref),
            )
        }
    reports = {
        row["report"]
        for session, turn in turns
        for row in db.execute(
            "SELECT report FROM report_deps WHERE session = ? AND turn = ?", (session, turn)
        )
    }
    for report in reports:
        db.execute("DELETE FROM report_deps WHERE report = ?", (report,))
        db.execute("DELETE FROM reports WHERE id = ?", (report,))


def record_action(
    db: sqlite3.Connection,
    ref: str,
    action: str,
    now: datetime | None = None,
    admitted: bool = False,
) -> bool:
    """Record a user's forget, unforget, erase, done or reopen. Only known items can be acted on,
    and an erase stays. An action that would change nothing (forgetting what is forgotten, reopening
    what the person did not close) writes no row and returns False.
    """
    with writing(db):
        # `admitted`: erase has already decided, in its own transaction, that this ID is to be
        # recorded
        if not admitted:
            check_ref(db, ref, action)
        state = action_states(db).get(ref) or ActionState()
        if action != "erase" and (
            state.visible == (action == "unforget")
            if action in ("forget", "unforget")
            else state.person_done == (action == "done")
        ):
            return False
        moment = (now or datetime.now(timezone.utc)).isoformat()
        db.execute(
            "INSERT INTO actions (ref, action, at, seq) VALUES (?,?,?,?)",
            (ref, action, moment, next_seq(db)),
        )
        return True


def forget(db: sqlite3.Connection, ref: str, now: datetime | None = None) -> bool:
    """Hide a note from status, undoing whatever it did, while keeping its data."""
    return record_action(db, ref, "forget", now)


def unforget(db: sqlite3.Connection, ref: str, now: datetime | None = None) -> bool:
    """Bring a forgotten note back, along with whatever it did."""
    return record_action(db, ref, "unforget", now)


def erase(
    db: sqlite3.Connection,
    ref: str,
    now: datetime | None = None,
    strict: bool = False,
    files: Callable[[set[str]], None] | None = None,
) -> bool:
    """Remove a note's text and its source message from this store's files for good, keeping only
    the ID. Dependent saved reports always go. A colliding ID raises and nothing changes; an erased
    ID is a success that changes nothing. Otherwise the text is scrubbed and the erase is recorded,
    even for an ID whose records are excluded now (a sanctioned caller), so nothing is served after
    the folder is allowed again. `strict` is the command line's: an excluded or unknown ID is
    refused exactly as every command refuses it, decided here, in the same write transaction as the
    erase.

    The old bytes of the text stay in the store's journal until a checkpoint truncates it. The
    erase transaction marks one as owed, and this returns False when a reader still holds the
    journal, so the caller can say so. Whoever opens the store next retries until the mark clears.

    `files` blanks the same text in files kept outside the store. It is given the IDs of every
    erased note and of every message such a note was written in. The erase transaction first
    commits, under the write lock and after the ID is checked again, a mark saying the files are
    owed, and only then are the files replaced, each in one step, under the lock again. If the
    process is cut off in between, the mark stays and whoever opens the store next (`settle_files`)
    finishes the job, so the files never stay behind the record. Blanking a blank line changes
    nothing, so running it twice is safe.
    """
    db.execute("BEGIN IMMEDIATE")
    try:
        from tabstop.store import codex_store

        if not admit_erase(db, ref, strict):
            db.execute("COMMIT")
            return True
        if not codex_store.erase(
            db, ref
        ):  # a Codex message is remembered by a fingerprint, not its ID
            record_action(db, ref, "erase", now, admitted=True)
            scrub(db, ref)
            if files is not None:
                owe_files(db)
        checkpoint.owe(db)
        db.execute("COMMIT")
    except BaseException:  # a cut-off process rolls back too
        db.execute("ROLLBACK")
        raise
    if files is not None:
        settle_files(db, files)
    return checkpoint.settle(db, checkpoint.ERASE_WAIT_MS)


FILES_OWED = "files_owed"


def owe_files(db: sqlite3.Connection) -> None:
    """Inside the erase transaction: one more rewrite of the imported files is owed."""
    db.execute(
        "INSERT INTO meta (key, value) VALUES (?, 1) ON CONFLICT(key) DO UPDATE SET "
        "value = value + 1",
        (FILES_OWED,),
    )


def settle_files(db: sqlite3.Connection, files: Callable[[set[str]], None]) -> bool:
    """Blank the erased text in the files kept outside the store, when a rewrite is owed. Holds the
    write lock, so two erases never replace the same file at once, and clears the mark only if no
    erase landed since it was read. False when the lock is held elsewhere, to try on the next open.
    """
    from .meta import meta_value
    from .states import erased_sources

    if not meta_value(db, FILES_OWED):
        return True
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        return False
    try:
        seen = meta_value(db, FILES_OWED)
        if seen:
            files(erased_sources(db))
            db.execute("UPDATE meta SET value = 0 WHERE key = ? AND value = ?", (FILES_OWED, seen))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return True


def admit_erase(db: sqlite3.Connection, ref: str, strict: bool) -> bool:
    """Check that an ID may be erased. False when it is erased already, after dropping reports."""
    try:
        check_ref(db, ref, "erase")
        return True
    except UnknownRef as refusal:
        if refusal.reason == "collision" or strict:
            raise
        if refusal.reason == "erased":
            drop_reports(db, {ref})
            return False
        if not holds_anything(db, ref):
            raise  # the store holds nothing of it: a plain unknown ID
        return True


def holds_anything(db: sqlite3.Connection, ref: str) -> bool:
    return db.execute(
        "SELECT 1 FROM event_rows WHERE ref = ? UNION SELECT 1 FROM note_rows WHERE ref = ? OR "
        "event_ref = ? "
        "UNION SELECT 1 FROM report_deps WHERE kind != 'folder' AND (value = ? OR event = ?)",
        (ref, ref, ref, ref, ref),
    ).fetchone() is not None or runs_module().holds(db, ref)


def scrub(db: sqlite3.Connection, ref: str) -> None:
    """Blank the text of a note, its source message, every note written in that message and what
    was derived from them."""
    sources = db.execute(
        "SELECT DISTINCT event_ref FROM note_rows WHERE ref = ?", (ref,)
    ).fetchall()
    event_refs = {row["event_ref"] for row in sources} | {ref}
    drop_reports(db, event_refs)
    for event_ref in event_refs:
        db.execute(
            "INSERT INTO events_search (events_search, rowid, text) SELECT 'delete', id, text FROM "
            "event_rows "
            "WHERE ref = ? AND text != ''",
            (event_ref,),
        )
        db.execute("UPDATE event_rows SET text = '' WHERE ref = ?", (event_ref,))
        db.execute("DELETE FROM problems WHERE event_ref = ?", (event_ref,))
    for event_ref in event_refs:
        db.execute(
            "UPDATE note_rows SET text = '', target = '', named = '' "
            "WHERE ref = ? OR event_ref = ?",
            (event_ref, event_ref),
        )
    for event_ref in event_refs:
        db.execute("DELETE FROM test_runs WHERE event_ref = ?", (event_ref,))
        db.execute("DELETE FROM pending_tests WHERE event_ref = ?", (event_ref,))
        db.execute(
            "DELETE FROM work WHERE event_ref = ? OR (event_ref = '' AND "
            "substr(ref, 1, instr(ref, ':') - 1) = ?)",
            (event_ref, event_ref),
        )
    for event_ref in event_refs:
        runs_module().erase(db, event_ref)
    db.execute("INSERT INTO events_search (events_search) VALUES ('optimize')")

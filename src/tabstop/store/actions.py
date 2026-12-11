"""Record what the user does to a note or message: forget, unforget and erase."""

import contextlib
import sqlite3
import time
from collections import namedtuple
from collections.abc import Callable
from datetime import datetime, timezone

from . import checkpoint
from .errors import UnknownRef
from .meta import next_seq
from .paths import runs_module
from .refs import check_ref
from .states import REGISTERS, ActionState, action_states, at_moment, moment, winners
from .transactions import writing


def reports_hit(db: sqlite3.Connection, refs: set[str]) -> set[int]:
    """The saved reports an erase of these refs deletes: every report that read any turn holding
    one of them, known from live rows or from what reports saved. The only place that decides it."""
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
    return {
        row["report"]
        for session, turn in turns
        for row in db.execute(
            "SELECT report FROM report_deps WHERE session = ? AND turn = ?", (session, turn)
        )
    }


def drop_reports(db: sqlite3.Connection, refs: set[str]) -> None:
    """Delete every report `reports_hit` names."""
    for report in reports_hit(db, refs):
        db.execute("DELETE FROM report_deps WHERE report = ?", (report,))
        db.execute("DELETE FROM reports WHERE id = ?", (report,))


def record_action(
    db: sqlite3.Connection,
    ref: str,
    action: str,
    now: datetime | None = None,
    admitted: bool = False,
    received: bool = False,
) -> bool:
    """Record a user's forget, unforget, erase, done or reopen. Only known items can be acted on,
    and an erase stays. An action that would change nothing (forgetting what is forgotten, reopening
    what the person did not close) writes no row and returns False.

    A local action is stamped after the register's current winner (a hybrid logical clock), so it
    wins here and on every machine even when the clock is behind a received action. A `received`
    action keeps its own time and is always written, even when it matches the state, so the time it
    carried is held and the same file is not new again.
    """
    with writing(db):
        # `admitted`: erase has already decided, in its own transaction, that this ID is to be
        # recorded
        if not admitted:
            check_ref(db, ref, action)
        state = action_states(db).get(ref) or ActionState()
        if (
            action != "erase"
            and not received
            and (
                state.visible == (action == "unforget")
                if action in ("forget", "unforget")
                else state.person_done == (action == "done")
            )
        ):
            return False
        stamp = now or datetime.now(timezone.utc)
        won = winners(state.events).get(REGISTERS.get(action, ""))
        if stamp.tzinfo is None:  # a time with no offset is UTC, as `moment` reads it
            stamp = stamp.replace(tzinfo=timezone.utc)
        if won is not None and not received:
            with contextlib.suppress(OverflowError):  # a winner at the end of time: keep the clock
                stamp = max(stamp, at_moment(moment(won[1]) + 1))
        db.execute(
            "INSERT INTO actions (ref, action, at, seq) VALUES (?,?,?,?)",
            (ref, action, stamp.isoformat(), next_seq(db)),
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
) -> "EraseResult":
    """Remove a note's text and its source message from this store's files for good, keeping only
    the ID. Dependent saved reports always go. A colliding ID raises and nothing changes; an erased
    ID is a success that changes nothing. Otherwise the text is scrubbed and the erase is recorded,
    even for an ID whose records are excluded now (a sanctioned caller), so nothing is served after
    the folder is allowed again. `strict` is the command line's: an excluded or unknown ID is
    refused exactly as every command refuses it, decided here, in the same write transaction as the
    erase.

    The old bytes of the text stay in the store's journal until a checkpoint truncates it. The
    erase transaction marks one as owed, and the result's `journal_clean` is False when a reader
    still holds the journal, so the caller can say so. Its `files_done` is False when the imported
    files could not all be blanked, or the lock was held elsewhere, so the record is erased but
    some copies are pending and the next open retries.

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
        if not erase_within(db, ref, now, strict, files is not None):
            db.execute("COMMIT")
            # an erased ID owes nothing new, but files may still be owed from the first erase
            files_done = files is None or settle_files(db, files, force=True)
            return EraseResult(True, files_done)
        db.execute("COMMIT")
    except BaseException:  # a cut-off process rolls back too
        db.execute("ROLLBACK")
        raise
    files_done = True
    if files is not None:
        files_done = settle_files(db, files, force=True)
    return EraseResult(checkpoint.settle(db, checkpoint.ERASE_WAIT_MS), files_done)


def erase_within(
    db: sqlite3.Connection,
    ref: str,
    now: datetime | None = None,
    strict: bool = False,
    owes_files: bool = False,
) -> bool:
    """The writes of one erase, inside the caller's open write transaction, which commits or rolls
    them back with its own. False when the ID is erased already and nothing was written. The caller
    settles the files and the journal after its commit."""
    from tabstop.store import codex_store

    if not admit_erase(db, ref, strict):
        return False
    if not codex_store.erase(db, ref):  # a Codex message is remembered by a fingerprint, not its ID
        record_action(db, ref, "erase", now, admitted=True)
        scrub(db, ref)
        if owes_files:
            owe_files(db)
    checkpoint.owe(db)
    return True


class EraseResult(namedtuple("EraseResult", ["journal_clean", "files_done"])):
    """What an erase finished. The record is erased in either case. A plain namedtuple, because a
    typing.NamedTuple class loads ast on Python 3.14, which a hook must not import."""

    __slots__ = ()

    @property
    def complete(self) -> bool:
        return bool(self.journal_clean and self.files_done)


FILES_OWED = "files_owed"


def owe_files(db: sqlite3.Connection) -> None:
    """Inside the erase transaction: one more rewrite of the imported files is owed."""
    db.execute(
        "INSERT INTO meta (key, value) VALUES (?, 1) ON CONFLICT(key) DO UPDATE SET "
        "value = value + 1",
        (FILES_OWED,),
    )


FILES_FAILED_AT = "files_failed_at"  # the owed erase retry
NAMES_FAILED_AT = "names_failed_at"  # the one-time clean-up of erased names, kept apart
FILES_RETRY_SECONDS = 600


def backed_off(db: sqlite3.Connection, stamp: str = FILES_FAILED_AT) -> bool:
    """Whether the imported files failed within the last ten minutes, so an ordinary open leaves
    them alone. The erase retry and the legacy clean-up of erased names each have their own stamp,
    so a clean-up that keeps failing never holds back an owed erase."""
    from .meta import meta_value

    failed = meta_value(db, stamp)
    return bool(failed and 0 <= time.time() - failed < FILES_RETRY_SECONDS)


def settle_files(db: sqlite3.Connection, files: Callable[..., None], force: bool = False) -> bool:
    """Blank the erased text in the files kept outside the store, when a rewrite is owed. Holds the
    write lock, so two erases never replace the same file at once, and clears the mark only if no
    erase landed since it was read. False when the lock is held elsewhere, to try on the next open.
    A rewrite that failed because a file could not be read or replaced is not tried again by an
    ordinary open for ten minutes, so one unreadable file does not make every open scan them all.
    The time of the failure is in the store's meta table. The erase itself passes `force`."""
    from .meta import meta_value
    from .states import erased_sources

    if not meta_value(db, FILES_OWED):
        return True
    if not force and backed_off(db):
        return False
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        return False
    try:
        seen = meta_value(db, FILES_OWED)
        if seen:
            files(erased_sources(db))
            db.execute("UPDATE meta SET value = 0 WHERE key = ? AND value = ?", (FILES_OWED, seen))
            db.execute("DELETE FROM meta WHERE key = ?", (FILES_FAILED_AT,))
        db.execute("COMMIT")
    except OSError:  # a file could not be read or replaced, so the rewrite stays owed for later
        db.execute("ROLLBACK")
        _note_failure(db)
        return False
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return True


def _note_failure(db: sqlite3.Connection) -> None:
    """Record when the rewrite last failed. Failing to record it only means one more try."""
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
            "value = excluded.value",
            (FILES_FAILED_AT, int(time.time())),
        )
        db.execute("COMMIT")
    except sqlite3.Error:
        if db.in_transaction:
            db.execute("ROLLBACK")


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
        "event_ref = ? UNION SELECT 1 FROM peer_notes WHERE ref = ? OR event_ref = ? "
        "UNION SELECT 1 FROM report_deps WHERE kind != 'folder' AND (value = ? OR event = ?)",
        (ref, ref, ref, ref, ref, ref, ref),
    ).fetchone() is not None or runs_module().holds(db, ref)


def scrub_targets(db: sqlite3.Connection, ref: str) -> set[str]:
    """The IDs `scrub` of `ref` works on: the ID itself and every message a note of that ID was
    written in, in notes and in suggestions, and the identical Codex messages of an erase. The only
    place that decides it."""
    found = {ref}
    found |= {
        row["event_ref"]
        for row in db.execute("SELECT DISTINCT event_ref FROM note_rows WHERE ref = ?", (ref,))
    }
    found |= {  # a suggestion keeps its message only in peer_notes
        row["event_ref"]
        for row in db.execute(
            "SELECT DISTINCT event_ref FROM peer_notes WHERE ref = ? AND event_ref != ''", (ref,)
        )
    }
    from tabstop.store import codex_store

    # a Codex erase also takes every identical message of the session, whatever project it carries
    found |= {one["ref"] for one in codex_store.doomed_for(db, ref)[1].values()}
    return found


def scrub_closure(db: sqlite3.Connection, refs: set[str]) -> set[str]:
    """Everything scrubbing these IDs can reach, however many hops: an ID that is also the ID of
    a note leads on to that note's messages. A fixed point of `scrub_targets` over finite rows, so
    it always ends, and scrubbing any member works on a subset of it."""
    reached = set(refs)
    waiting = list(refs)
    while waiting:
        for one in scrub_targets(db, waiting.pop()) - reached:
            reached.add(one)
            waiting.append(one)
    return reached


def accepted_copies(db: sqlite3.Connection, event_refs) -> set[str]:
    """The rules this person accepted from the suggestions an erase of these messages reaches. An
    accepted rule is a note of its own, so it is erased too: a note you erased stays erased."""
    found: set[str] = set()
    for event_ref in event_refs:
        for row in db.execute(
            "SELECT accepted_ref FROM peer_notes WHERE (ref = ? OR event_ref = ?) "
            "AND accepted_ref != ''",
            (event_ref, event_ref),
        ):
            found.add(row["accepted_ref"])
    return found


def scrub(db: sqlite3.Connection, ref: str) -> None:
    """Blank the text of a note, its source message, every note written in that message and what
    was derived from them."""
    from tabstop.store import codex_store
    from tabstop.store.attribution import remove_message

    event_refs = scrub_targets(db, ref)
    codex_store.remember_messages(db, event_refs)  # before the text is blanked
    drop_reports(db, event_refs)
    accepted = accepted_copies(db, event_refs)
    for event_ref in event_refs:  # kept, so no later bundle brings the message back
        db.execute("INSERT OR IGNORE INTO erased_messages (event_ref) VALUES (?)", (event_ref,))
    for event_ref in event_refs:
        db.execute(
            "INSERT INTO events_search (events_search, rowid, text) SELECT 'delete', id, text FROM "
            "event_rows "
            "WHERE ref = ? AND text != ''",
            (event_ref,),
        )
        db.execute("UPDATE event_rows SET text = '' WHERE ref = ?", (event_ref,))
        db.execute("DELETE FROM problems WHERE event_ref = ?", (event_ref,))
    for event_ref in event_refs:  # every row of the message, a suggestion included
        db.execute(
            "UPDATE peer_notes SET text = '', target = '', named = '' "
            "WHERE ref = ? OR event_ref = ? OR accepted_ref = ?",
            (event_ref, event_ref, event_ref),
        )
    for event_ref in event_refs:
        remove_message(db, event_ref)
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
    for own in sorted(accepted):  # the rule accepted from an erased suggestion goes the same way
        record_action(db, own, "erase", admitted=True)
        scrub(db, own)

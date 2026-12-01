"""Write transactions with a bounded lock wait."""

import contextlib
import functools
import sqlite3
import time
from contextlib import contextmanager

from tabstop.ingest.transcript import OutOfTime


def begin(db: sqlite3.Connection, deadline: float | None = None) -> None:
    """Open a write transaction, waiting for a lock only for the time left before the deadline. A
    passed deadline skips the attempt.
    """
    if deadline is None:
        db.execute(f"PRAGMA busy_timeout = {LOCK_WAIT_MS}")
    else:
        left = deadline - time.monotonic()
        if left <= 0:
            raise OutOfTime
        db.execute(f"PRAGMA busy_timeout = {max(1, int(left * 1000))}")
    db.execute("BEGIN IMMEDIATE")


def rollback(db: sqlite3.Connection) -> None:
    """Roll back a transaction that is still open, for a caller already handling an error. A failed
    COMMIT may have ended it, and a rollback that fails too must never hide the first error."""
    if db.in_transaction:
        with contextlib.suppress(sqlite3.Error):
            db.execute("ROLLBACK")


@contextmanager
def writing(db: sqlite3.Connection):
    """Run a write inside a write transaction: the caller's own when one is open (a batch, a
    preview's savepoint), otherwise one opened here, so a sequence number and the row it numbers are
    committed together and no reader can acknowledge the number first.
    """
    if db.in_transaction:
        yield
        return
    begin(db)
    try:
        yield
        db.execute("COMMIT")
    except BaseException:  # a failed COMMIT can leave the transaction open, so it rolls back too
        rollback(db)  # a failing ROLLBACK must not replace the error that got us here
        raise


LOCK_WAIT_MS = 30_000


@contextmanager
def ingest_durability(db: sqlite3.Connection):
    """Run one INGEST transaction under synchronous = NORMAL, then put FULL back."""
    if db.in_transaction:
        yield
        return
    db.execute("PRAGMA synchronous = NORMAL")
    try:
        yield
    finally:
        try:
            db.execute("PRAGMA synchronous = FULL")
        except sqlite3.Error:
            # a connection that could not go back to FULL must never carry a user action or the
            # delivery cursor
            db.close()
            raise


def ingest_transaction(function):
    """Decorator: run an ingest writer (rows plus the read offset in one transaction) under
    ingest_durability.
    """

    @functools.wraps(function)
    def wrapped(db, *args, **kwargs):
        with ingest_durability(db):
            return function(db, *args, **kwargs)

    return wrapped


def is_busy(error: sqlite3.Error) -> bool:
    """Only SQLite's own busy and locked codes mean "try again later"."""
    code = getattr(error, "sqlite_errorcode", None)
    if code is None:  # Python 3.10 carries no code, only SQLite's own message for the two states
        return str(error) in ("database is locked", "database table is locked")
    return (code & 0xFF) in (5, 6)  # SQLITE_BUSY, SQLITE_LOCKED: Python names them only from 3.11

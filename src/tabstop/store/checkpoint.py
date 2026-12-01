"""The journal checkpoint an erase owes, kept as a mark in the store until it is done.

Erase blanks text inside its transaction, but the old bytes stay in the store's journal until a
checkpoint truncates it, and that cannot finish while another reader holds the journal. So the
erase transaction adds one to a counter, and whoever opens the store next retries until it clears.
"""

import sqlite3

from .meta import meta_value

OWED = "checkpoint_owed"
ERASE_WAIT_MS = 250  # erase waits this long for a reader before it says the journal is held
BUSY_WORDS = (
    "The text is gone from the record, but its old bytes stay in the store's journal until other "
    "Tabstop commands finish. Run tabstop status to try clearing them again."
)


FILES_WORDS = (
    "The erase is done in the store, but some imported copies still hold the text. The next "
    "Tabstop command that opens the store for writing tries again, at most every ten minutes. "
    "This command exits with code 3 because of it."
)


def owe(db: sqlite3.Connection) -> None:
    """Inside the erase transaction: one more checkpoint is owed."""
    db.execute(
        "INSERT INTO meta (key, value) VALUES (?, 1) ON CONFLICT(key) DO UPDATE SET "
        "value = value + 1",
        (OWED,),
    )


def run(db: sqlite3.Connection, wait_ms: int) -> bool:
    """Truncate the journal, waiting up to wait_ms for readers. True when it was done in full."""
    from .transactions import LOCK_WAIT_MS

    db.execute(f"PRAGMA busy_timeout = {wait_ms}")
    try:
        busy, log, moved = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        db.execute(f"PRAGMA busy_timeout = {LOCK_WAIT_MS}")
    return busy == 0 and log == moved


def settle(db: sqlite3.Connection, wait_ms: int = 0) -> bool:
    """Do the checkpoint that is owed. True when none is owed or it was done in full.

    The mark is cleared only if it still holds the value read here, so an erase that commits after
    this read keeps its own checkpoint owed.
    """
    seen = meta_value(db, OWED)
    if not seen:
        return True
    try:
        if not run(db, wait_ms):
            return False
        db.execute("UPDATE meta SET value = 0 WHERE key = ? AND value = ?", (OWED, seen))
    except (
        sqlite3.OperationalError
    ):  # a lock held elsewhere: the mark stays and a later open retries
        return False
    return True

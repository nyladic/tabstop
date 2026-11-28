"""Counters and per-session delivery marks kept in the meta table."""

import hashlib
import sqlite3

TOOL = "claude"


def next_seq(db: sqlite3.Connection) -> int:
    """Take the next delivery number. Called inside a write transaction, so numbers follow commit
    order.
    """
    db.execute("UPDATE meta SET value = value + 1 WHERE key = 'seq'")
    return db.execute("SELECT value FROM meta WHERE key = 'seq'").fetchone()[0]


def meta_value(db: sqlite3.Connection, key: str) -> int | None:
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


# The marks of the one-time repairs for stores an older Tabstop read (ingest/repair.py), in order.
# repair_10 files each stored test run and edit under the folder it ran in. It replaces repair_9,
# which a build before 0.3.0 set after filing runs alone, so a store it marked has its edits filed
REPAIRS = ("repair_6", "repair_7", "repair_8", "repair_10")
# Set once the runs an older reader filed were set aside to wait for repair_10 (PARKED in test_runs)
PARKED_MARK = "parked_10"
# test_runs.hidden while repair_10 has not yet checked the folder an older reader's run ran in
PARKED = 2
# test_runs.hidden while such a run's transcript is gone or in a folder that is off, so it can not
# be checked now and waits, left out like PARKED, until the transcript can be read again
AWAY = 3


def refile_key(path: str) -> str:
    """The mark repair_10 sets on a main transcript once each of its runs is checked."""
    return "r10:" + hashlib.sha1(path.encode()).hexdigest()[:16]


def set_meta(db: sqlite3.Connection, key: str, value: int) -> None:
    db.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = "
        "excluded.value",
        (key, value),
    )


def stable_seq(db: sqlite3.Connection, key: str) -> int:
    """A rebuild keeps the number an item already had; anything else takes the next one."""
    row = db.execute("SELECT seq FROM seq_keep WHERE key = ?", (key,)).fetchone()
    return row["seq"] if row else next_seq(db)


def max_seq(db: sqlite3.Connection) -> int:
    """The newest delivery number committed so far."""
    return meta_value(db, "seq") or 0


def delivered_to(db: sqlite3.Connection, session: str) -> int | None:
    row = db.execute("SELECT seq FROM delivered WHERE session = ?", (session,)).fetchone()
    return row["seq"] if row else None


def deliver(db: sqlite3.Connection, session: str, seq: int, generation: int) -> bool:
    """Record a delivery in one conditional write: only while the rebuild generation is still the
    one the text was read under and no rebuild is running. The cursor never moves back. True when it
    was recorded, False when the acknowledgement was refused.
    """
    cursor = db.execute(
        "INSERT INTO delivered (session, seq) SELECT ?, ? WHERE (SELECT value FROM meta WHERE key "
        "= 'rebuild_generation') = ? "
        "AND COALESCE((SELECT value FROM meta WHERE key = 'rebuilding'), 0) = 0 "
        "ON CONFLICT(session) DO UPDATE SET seq = max(seq, excluded.seq)",
        (session, seq, generation),
    )
    return cursor.rowcount > 0

"""The run pass: a main transcript's run facts, read from the file's own agent cursor.

Hooks never run it. A hook may move a file's ordinary cursor past a spawn, an edit or a commit, so
the facts have a cursor of their own, and only commands that read for the person advance it.
"""

import hashlib
import os
import sqlite3
import stat as stat_module
from pathlib import Path

from tabstop.core import jsontext
from tabstop.core.projects import Scope, locate
from tabstop.ingest.transcript import Counts, scan_claude

from . import runs, transactions
from .scope import ignored_paths, readable, scope_folders
from .sources import BATCH_BYTES, prefix_digest, replay_step, samples_of, source_file
from .states import erased_event_refs
from .transactions import begin


def read_runs(db: sqlite3.Connection, path: Path, on_batch=None) -> None:
    """Bring one main transcript's run facts up to date, a batch at a time. The digest of what has
    been read is checked once and then carried from batch to batch, so each byte is hashed once.
    on_batch, when given, is told where the cursor stands after each stored batch."""
    held: dict = {}
    try:
        while True:
            more = step(db, path, held)
            if on_batch and "digest" in held:
                on_batch(held["digest"][2])
            if not more:
                return
    except (OSError, sqlite3.OperationalError, jsontext.BadJSON):
        return  # a file lost or cut, or a store busy, is expected. Anything else goes to the caller


def step(db: sqlite3.Connection, path: Path, held: dict) -> bool:
    """Read and store one batch from the agent cursor. True when more of the file remains."""
    seen = os.lstat(path)
    if not stat_module.S_ISREG(seen.st_mode) or not readable(db, path):
        return False
    cursor = db.execute("SELECT * FROM agent_cursors WHERE path = ?", (str(path),)).fetchone()
    found = where(cursor)
    base = None
    if cursor is not None:
        base = known_digest(path, cursor, seen, held)
        if base is None:
            cursor = None
    if cursor is not None and cursor["read_to"] == seen.st_size:
        queue_done(db, path, seen.st_size)
        return False
    start, root, here = (
        (cursor["read_to"], cursor["root"], cursor["here"]) if cursor else (0, "", "")
    )
    waiting = runs.pending_commits(db, path.stem)
    scan = scan_claude(
        path,
        start,
        root,
        0,
        locate,
        here,
        BATCH_BYTES,
        None,
        Counts(),
        seen.st_size,
        waiting,
        False,
    )
    if scan.error and scan.settled == start:
        return False
    with source_file(path) as file:
        digest = prefix_digest(
            file, scan.settled, base.copy() if base else None, start if base else 0
        )
        samples = samples_of(file, scan.settled)
    after = os.lstat(path)
    if (after.st_ino, after.st_mtime_ns) != (seen.st_ino, seen.st_mtime_ns):
        held.clear()  # the file moved while it was read: facts and digest may differ, keep neither
        return True
    if not keep(db, path, scan, seen, digest.hexdigest(), found):
        held.clear()  # another process stored this batch first, and carries on from there
        return False
    held["digest"] = (seen.st_ino, seen.st_dev, scan.settled, digest, samples)
    return scan.more


def where(cursor) -> tuple | None:
    """What a cursor said when a batch began, to tell at its commit whether another process moved
    it meanwhile."""
    return None if cursor is None else (cursor["inode"], cursor["read_to"], cursor["head"])


def known_digest(path: Path, cursor, seen: os.stat_result, held: dict):
    """The digest of the bytes the cursor stands behind, or None when the file is no longer the one
    it was set in: not the same file, shorter, not ending in a line break, or hashing differently.
    A digest carried from the last batch of this run is trusted; otherwise the prefix is hashed
    once, as main ingestion's full mode does."""
    if cursor["inode"] != seen.st_ino or cursor["read_to"] > seen.st_size:
        return None
    carried = held.get("digest")
    if carried and carried[:3] == (cursor["inode"], seen.st_dev, cursor["read_to"]):
        return carried[3] if still_the_file(path, cursor["read_to"], carried[4]) else None
    if (cursor["read_to"], cursor["seen_mtime"]) == (seen.st_size, seen.st_mtime_ns):
        return hashlib.sha1()  # nothing is left to read, so nothing is extended
    with source_file(path) as file:
        if cursor["read_to"]:
            file.seek(cursor["read_to"] - 1)
            if file.read(1) != b"\n":
                return None
        digest = prefix_digest(file, cursor["read_to"])
    return digest if digest.hexdigest() == cursor["head"] else None


def still_the_file(path: Path, read_to: int, samples: tuple) -> bool:
    """The cheap check between two batches of one run: the byte before the cursor is a line break
    and the first and last 64 KB are as they were. A rewrite confined between those samples is
    caught by the full-prefix check that starts the next run, which reads the file again."""
    with source_file(path) as file:
        if read_to:
            file.seek(read_to - 1)
            if file.read(1) != b"\n":
                return False
        return samples_of(file, read_to) == samples


def queue_done(db: sqlite3.Connection, path: Path, size: int) -> None:
    """A queued file that is already read to its end leaves the replay list."""
    if db.execute("SELECT 1 FROM agent_replay WHERE path = ?", (str(path),)).fetchone():
        begin(db)
        try:
            replay_step(db, str(path), size, False)
            db.execute("COMMIT")
        except BaseException:
            transactions.rollback(db)
            raise


def keep(
    db: sqlite3.Connection, path: Path, scan, seen: os.stat_result, head: str, found: tuple | None
) -> bool:
    """Store one batch, unless the cursor is no longer where the batch began: a command and the
    background reader can read the same file at once, and only the first to commit keeps it.
    Returns whether it was stored."""
    begin(db)
    try:
        now = db.execute("SELECT * FROM agent_cursors WHERE path = ?", (str(path),)).fetchone()
        if where(now) != found:
            db.execute("ROLLBACK")
            return False
        if readable(db, path):
            runs.keep_main(
                db,
                path.stem,
                scan,
                erased_event_refs(db),
                ignored_paths(db),
                Scope(scope_folders(db)),
            )
            db.execute(
                "INSERT OR REPLACE INTO agent_cursors VALUES (?,?,?,?,?,?,?)",
                (
                    str(path),
                    seen.st_ino,
                    scan.settled,
                    scan.root,
                    scan.here,
                    head,
                    seen.st_mtime_ns,
                ),
            )
            replay_step(db, str(path), scan.settled, scan.more)
        db.execute("COMMIT")
    except BaseException:
        transactions.rollback(db)
        raise
    return True

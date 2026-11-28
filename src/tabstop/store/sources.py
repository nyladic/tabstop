"""Transcript sources: sub-agent files, content digests and per-batch stamps."""

import hashlib
import os
import sqlite3
import stat as stat_module
import time
from contextlib import contextmanager
from pathlib import Path

from tabstop.core.projects import (
    Scope,
    locate,
)
from tabstop.ingest.transcript import Counts, OutOfTime, scan_claude

from .meta import meta_value, next_seq
from .paths import is_rollout, owning_session
from .scope import ignored_paths, note_skips, readable, scope_folders
from .states import erased_event_refs
from .transactions import begin

SAMPLE_BYTES = 64 * 1024


HASH_CHUNK = 1 << 20


def source_of(db: sqlite3.Connection, session: str) -> str:
    """The exact path of the source a session was last read from, or empty when it has none."""
    row = db.execute(
        "SELECT path FROM sources WHERE session = ? ORDER BY read_at DESC, path LIMIT 1", (session,)
    ).fetchone()
    return row["path"] if row else ""


def session_root(db: sqlite3.Connection, session: str) -> str:
    """Return the session's current project root as last read."""
    row = db.execute(
        "SELECT current_root FROM sources WHERE session = ? ORDER BY read_at DESC LIMIT 1",
        (session,),
    ).fetchone()
    return row["current_root"] if row else ""


def read_subagent(
    db: sqlite3.Connection, path: Path, snap: tuple[int, int] | None = None, on_batch=None
) -> bool:
    """Read a subagent file's new lines for test commands and results only. Its place is kept in
    test_cursors, not in sources, which holds one row per real session. A file that shrank or
    changed identity is read again from its start.
    """
    stored = False
    try:
        from tabstop.store import runmeta
        from tabstop.store import runs as runmeta_runs

        while True:
            if not readable(db, path) or not runmeta.admit_child(db, path):
                unqueue(db, path)
                return stored
            stat = path.stat()
            size, mtime = snap or (stat.st_size, stat.st_mtime_ns)
            row = db.execute("SELECT * FROM test_cursors WHERE path = ?", (str(path),)).fetchone()
            replay = replay_due(db, path)
            if (
                not replay
                and row
                and (row["inode"], row["seen_size"], row["seen_mtime"])
                == (
                    stat.st_ino,
                    size,
                    mtime,
                )
            ):
                return stored
            start = (
                row["read_to"]
                if row and not replay and row["inode"] == stat.st_ino and row["read_to"] <= size
                else 0
            )
            waiting = frozenset(r[0] for r in db.execute("SELECT ref FROM pending_tests"))
            waiting |= runmeta_runs.waiting_commits(db, path)
            generation = meta_value(db, "scope_generation")
            scan = scan_claude(
                path, start, "", 0, locate, "", BATCH_BYTES, None, Counts(), size, waiting, True
            )
            batch = (stat, (size, mtime), generation, start == 0)
            if not keep_subagent_batch(db, path, scan, *batch):
                return stored
            stored = True
            if on_batch:
                on_batch(scan.settled)
            if not scan.more:
                return stored
    except (OSError, sqlite3.OperationalError):
        return stored


def replay_due(db: sqlite3.Connection, path) -> bool:
    """Whether a file queued by the schema 12 upgrade has not been read again yet."""
    found = db.execute("SELECT started FROM agent_replay WHERE path = ?", (str(path),)).fetchone()
    return found is not None and not found["started"]


def unqueue(db: sqlite3.Connection, path) -> None:
    """Take a subagent file that may not be opened off the replay queue, so the queue holds only
    what is still to read. Its test cursor goes too: should it be admitted later, it is read from
    its start, as the queue would have read it."""
    if db.execute("SELECT 1 FROM agent_replay WHERE path = ?", (str(path),)).fetchone():
        begin(db)
        try:
            db.execute("DELETE FROM agent_replay WHERE path = ?", (str(path),))
            db.execute("DELETE FROM test_cursors WHERE path = ?", (str(path),))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def replay_step(db: sqlite3.Connection, path: str, settled: int, more: bool) -> None:
    """After a batch of a queued file: mark it begun, and take it off the queue once the cursor has
    reached the size recorded at the upgrade. The same transaction moves the cursor."""
    db.execute("UPDATE agent_replay SET started = 1 WHERE path = ?", (path,))
    db.execute(
        "DELETE FROM agent_replay WHERE path = ? AND (size <= ? OR ? = 0)",
        (path, settled, int(more)),
    )


def keep_subagent_batch(db, path, scan, stat, seen, generation, fresh=False) -> bool:
    """Store one scanned batch of a subagent file. False, with nothing written, when the scope
    narrowed while it was read. `fresh` says the batch starts at the file's first byte."""
    owner, source = owning_session(path)
    begin(db)
    try:
        scope = Scope(scope_folders(db))
        if meta_value(db, "scope_generation") != generation and not readable(db, path):
            db.execute("ROLLBACK")
            return False
        from tabstop.core import testruns
        from tabstop.store import runs

        erased, ignored = erased_event_refs(db), ignored_paths(db)
        agent = path.stem.removeprefix("agent-")
        testruns.keep(db, owner, source, scan, erased, ignored, scope, agent=agent)

        runs.keep_child(db, path, scan, erased, ignored, scope, fresh)
        note_skips(db, path, scope)
        db.execute(
            "INSERT OR REPLACE INTO test_cursors (path, inode, read_to, seen_size, seen_mtime) "
            "VALUES (?,?,?,?,?)",
            (str(path), stat.st_ino, scan.settled, *((0, 0) if scan.more else seen)),
        )
        replay_step(db, str(path), scan.settled, scan.more)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return True


@contextmanager
def source_file(path):
    """Open a source for reading and lend it to the helpers below, which never close it. A Codex
    rollout is opened once, by file descriptor, without following a link, and that one descriptor is
    used for the whole batch; a Claude transcript is opened by path.
    """
    if is_rollout(path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if not stat_module.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(f"{path} is not a regular file")
            file = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
    else:
        file = Path(path).open("rb")  # noqa: SIM115 (closed in the finally below)
    try:
        yield file
    finally:
        file.close()


def prefix_digest(file, upto: int, digest=None, begin: int = 0, deadline: float | None = None):
    """Hash the bytes from begin to upto into a digest, continuing one already holding the bytes
    before begin. The deadline is checked between chunks. The file is borrowed: this seeks for
    itself and leaves it open.
    """
    digest = digest or hashlib.sha1()
    left = upto - begin
    file.seek(begin)
    while left > 0:
        if deadline is not None and time.monotonic() > deadline:
            raise OutOfTime
        chunk = file.read(min(left, HASH_CHUNK))
        if not chunk:
            break
        digest.update(chunk)
        left -= len(chunk)
    return digest


class Windows:
    """The byte ranges of one open file already read, so overlapping samples (the head, the tail
    before the old cursor, the tail before the new one) read each byte once. A range is answered
    from what is held and only the missing edges are read.
    """

    def __init__(self, file):
        self.file, self.parts = file, []  # parts: [begin, bytes], disjoint

    def read(self, begin: int, end: int) -> bytes:
        for start, data in self.parts:
            if start <= begin and start + len(data) >= end:
                return data[begin - start : end - start]
        touching = sorted(
            part for part in self.parts if part[0] + len(part[1]) >= begin and part[0] <= end
        )
        low = min([begin] + [part[0] for part in touching])
        high = max([end] + [part[0] + len(part[1]) for part in touching])
        buffer, at = b"", low
        for start, data in touching:
            if start > at:
                buffer += self._get(at, start)
            buffer += data[at - start :] if at > start else data
            at = start + len(data)
        if at < high:
            buffer += self._get(at, high)
        self.parts = [part for part in self.parts if part not in touching] + [[low, buffer]]
        return buffer[begin - low : end - low]

    def _get(self, begin: int, end: int) -> bytes:
        self.file.seek(begin)
        return self.file.read(end - begin)


def samples_of(file, upto: int, windows: "Windows | None" = None) -> tuple[str, str]:
    """Hash the first and the last 64 KB before upto, which costs the same however large the file
    is."""
    read = (
        windows.read
        if windows
        else (lambda begin, end: (file.seek(begin), file.read(end - begin))[1])
    )
    first = read(0, min(SAMPLE_BYTES, upto))
    last = read(max(0, upto - SAMPLE_BYTES), upto)
    return hashlib.sha1(first).hexdigest(), hashlib.sha1(last).hexdigest()


def sample_rewritten(
    row: sqlite3.Row, file, stat: os.stat_result, windows: "Windows | None" = None
) -> bool:
    """Tell by size, inode, the byte before the cursor and the two 64 KB samples whether the file is
    no longer the one we read.
    """
    if row["inode"] != stat.st_ino or stat.st_size < row["read_to"]:
        return True
    if row["read_to"] == 0:
        return False
    file.seek(row["read_to"] - 1)
    if file.read(1) != b"\n":
        return True
    return bool(row["sample_head"]) and samples_of(file, row["read_to"], windows) != (
        row["sample_head"],
        row["sample_tail"],
    )


def range_digest(file, begin: int, end: int, digest, deadline: float | None = None) -> str:
    """Hash one byte range on its own, feeding the same bytes to the running digest."""
    part, left = hashlib.sha1(), end - begin
    file.seek(begin)
    while left > 0:
        if deadline is not None and time.monotonic() > deadline:
            raise OutOfTime
        chunk = file.read(min(left, HASH_CHUNK))
        if not chunk:
            break
        part.update(chunk)
        digest.update(chunk)
        left -= len(chunk)
    return part.hexdigest()


def full_digest(
    db: sqlite3.Connection, file, source_key: str, row: sqlite3.Row, deadline: float | None = None
):
    """Hash everything read so far. None when the verified part, or any range a hook read and kept a
    digest of, no longer matches: an interior rewrite. `source_key` is the path string the source's
    ranges are kept under.
    """
    digest = prefix_digest(file, row["verified_to"], deadline=deadline)
    if digest.hexdigest() != row["head"]:
        return None
    position = row["verified_to"]
    for start, end, want in db.execute(
        "SELECT begin, end, digest FROM source_ranges WHERE path = ? AND begin >= ? AND end <= ? "
        "ORDER BY begin",
        (source_key, position, row["read_to"]),
    ).fetchall():
        if start < position:
            continue
        if start > position:
            digest = prefix_digest(file, start, digest, position, deadline)
        if range_digest(file, start, end, digest, deadline) != want:
            return None
        position = end
    return prefix_digest(file, row["read_to"], digest, position, deadline)


class Stamp:
    """One batch's bulk stamps, made inside the batch's write transaction: a block of sequence
    numbers reserved with one UPDATE of the allocator (gap-tolerant, monotonic: the write lock makes
    the reservation safe, and a rollback returns it), and the batch's distinct folders inserted
    once. The per-row triggers stay as the fallback for rows written any other way (they act only
    when seq is 0)."""

    def __init__(self, db: sqlite3.Connection, count: int):
        self.db = db
        self.folders: set[str] = set()
        self.rows = {
            table: db.execute(f"SELECT COALESCE(MAX(rowid), 0) FROM {table}").fetchone()[0]
            for table in ("event_rows", "work")
        }
        db.execute("UPDATE meta SET value = value + ? WHERE key = 'seq'", (max(count, 1),))
        self.top = db.execute("SELECT value FROM meta WHERE key = 'seq'").fetchone()[0]
        self.at = self.top - max(count, 1)

    def next(self, cwd: str) -> int:
        """The next reserved number, noting the folder of the row it numbers. Past the block, one
        more is taken from the allocator.
        """
        self.folders.add(cwd)
        if self.at < self.top:
            self.at += 1
            return self.at
        return next_seq(self.db)

    def flush(self) -> None:
        """Enter the batch's folders and check the single-writer rule: no row this batch inserted
        has seq 0 (a row written any other way).
        """
        self.db.executemany(
            "INSERT OR IGNORE INTO folders VALUES (?)", [(cwd,) for cwd in sorted(self.folders)]
        )
        for table, last in self.rows.items():
            if self.db.execute(
                f"SELECT 1 FROM {table} WHERE rowid > ? AND seq = 0 LIMIT 1", (last,)
            ).fetchone():
                raise RuntimeError(f"a row was written to {table} without a sequence number")


BATCH_BYTES = 4_000_000


EMPTY = hashlib.sha1(b"").hexdigest()

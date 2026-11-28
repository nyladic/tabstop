"""The background reader: one short-lived process that reads every transcript the hooks did not, then exits.

It is not a daemon. A hook starts it only when its lock file is free, it holds the lock for as long as it lives,
and it ends when a sweep finds nothing left to read. A kill loses at most one batch, because each batch commits alone."""

try:
    import fcntl
except ImportError:  # Windows has no flock, so the lock falls back to msvcrt
    fcntl = None
    import msvcrt
import itertools
import os
from pathlib import Path
import subprocess
import sys
import time

from tabstop_legacy.store import db as database
from tabstop_legacy.ingest import codex, repair

OFF = "TABSTOP_READER"  # set to "off" and no hook starts a reader; the tests use this so they leave nothing running


def lock_path(db=None) -> Path:
    """The lock sits beside the store, so each store has its own reader. Given a connection it is that file's, not the default one."""
    file = db.execute("PRAGMA database_list").fetchone()[2] if db is not None else ""
    return Path(f"{file or database.default_db_path()}.reader.lock")


def try_lock(db=None) -> int | None:
    """Take the reader lock without waiting. The lock lasts as long as the returned file stays open, and the system drops it if the process dies."""
    path = lock_path(db)
    database.refuse_real_store(path)  # under the test guard, refuse before the lock's folder or file is created beside a real store
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if fcntl:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        os.close(fd)
        return None
    return fd


def running() -> bool:
    """Tell whether a reader holds the lock now."""
    fd = try_lock()
    if fd is None:
        return True
    os.close(fd)
    return False


def rebuilding(db) -> bool:
    """Tell whether a rebuild is under way or was killed before the reader brought the rows back: the raw mark in the store.
    Hooks then neither deliver nor acknowledge. Only the reader clears it, after recovery."""
    return database.meta_value(db, "rebuilding") == 1


def recover(db) -> None:
    """Under the reader lock, once everything pending is read again, drop a killed rebuild's number map and clear its mark."""
    if rebuilding(db) and not pending(db, subagents=True):
        db.execute("DELETE FROM seq_keep")
        database.set_meta(db, "rebuilding", 0)


def start(program: Path) -> bool:
    """Start a detached reader unless one is running. Any failure is swallowed: the hook must not notice, and the next hook tries again."""
    try:
        if os.environ.get(OFF) == "off" or running():
            return False
        subprocess.Popen([sys.executable, str(program), "read"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        return True
    except Exception:
        return False


def pending(db, deadline: float | None = None, subagents: bool = False) -> list[tuple] | None:
    """List what is not read yet, newest first, as (path, size, mtime, unread bytes). Sizes are the snapshot a sweep reads up to.
    Subagent files are listed only for the background reader (subagents=True), never for a hook."""
    from tabstop_legacy.hooks import claude as hooks
    known = {row["path"]: row for row in db.execute("SELECT path, inode, seen_size, seen_mtime, unverified, read_to FROM sources")}
    if subagents:
        known.update({row["path"]: {**dict(row), "unverified": 0} for row in db.execute("SELECT path, inode, seen_size, seen_mtime, read_to FROM test_cursors")})
    found, seen = [], 0
    scope = database.scope_folders(db)
    for root in (hooks.transcripts_root(), hooks.imports_root()):
        for path in itertools.chain(hooks.walk_transcripts(root), hooks.walk_subagents(root) if subagents else ()):
            seen += 1
            if not database.readable(db, path, scope):
                continue
            if deadline is not None and seen % 64 == 1 and time.monotonic() > deadline:
                return None  # an estimate that does not fit its time is no estimate
            try:
                stat = path.stat()
            except OSError:
                continue
            row = known.get(str(path))
            if row and (row["inode"], row["seen_size"], row["seen_mtime"]) == (stat.st_ino, stat.st_size, stat.st_mtime_ns) and not row["unverified"]:
                continue
            found.append((-stat.st_mtime_ns, path, stat.st_size, stat.st_mtime_ns, max(0, stat.st_size - (row["read_to"] if row else 0))))
    for adm in codex.admissions(db):  # Codex sessions the scope admits, from Codex's own list; subagent sessions are never admitted
        seen += 1
        if deadline is not None and seen % 64 == 1 and time.monotonic() > deadline:
            return None
        try:
            stat = os.lstat(adm.path)
        except OSError:
            continue
        row = known.get(adm.path)
        if row and (row["inode"], row["seen_size"], row["seen_mtime"]) == (stat.st_ino, stat.st_size, stat.st_mtime_ns) and not row["unverified"]:
            continue
        found.append((-stat.st_mtime_ns, Path(adm.path), stat.st_size, stat.st_mtime_ns, max(0, stat.st_size - (row["read_to"] if row else 0))))
    return [(path, size, mtime, unread) for _, path, size, mtime, unread in sorted(found, key=lambda item: item[:2])]


def sweeps(db) -> None:
    """Read each pending file up to the size it had when the sweep began, then look again. Growth after the snapshot waits for the next sweep."""
    last = None
    while True:
        todo = pending(db, subagents=True)
        signature = [(str(path), size, mtime) for path, size, mtime, _ in todo]
        if not todo or signature == last:
            break  # nothing left, or a sweep that could not move anything
        last = signature
        left = sum(unread for *_, unread in todo)
        for path, size, mtime, unread in todo:
            database.set_meta(db, "backlog", left)
            database.read_file(db, path, snap=(size, mtime), mode="full",
                               on_batch=lambda settled, unread=unread, left=left: database.set_meta(db, "backlog", max(0, left - unread + max(0, size - settled))))
            left -= unread
    database.set_meta(db, "backlog", 0)


def run() -> int:
    """Be the reader if no other is: read everything pending, then leave."""
    fd = try_lock()
    if fd is None:
        return 0
    try:
        db = database.connect()
        try:
            sweeps(db)
            recover(db)
            repair.run(db)
        finally:
            db.close()
    finally:
        os.close(fd)
    return 0

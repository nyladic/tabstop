"""The background reader: one short-lived process that reads every transcript the hooks did not,
then exits.

It is not a daemon. A hook starts it only when its lock file is free, it holds the lock for as long
as it lives, and it ends when a sweep finds nothing left to read. A kill loses at most one batch,
because each batch commits alone.
"""

try:
    import fcntl
except ImportError:  # Windows has no flock, so the lock falls back to msvcrt
    fcntl = None  # type: ignore[assignment]  # the module is absent on this platform
    import msvcrt
import itertools
import os
import sqlite3
import sys
import time
from pathlib import Path

from tabstop.core.projects import one_read
from tabstop.store import connection, meta, paths, reader
from tabstop.store import scope as store_scope


class _Subprocess:
    """`subprocess` stands behind this name and is imported when a reader is actually started, so a
    hook that finds one running never loads it (about 6 ms). Tests patch
    `reader.subprocess.Popen`; the patch lands here and the code below reads it back from here.
    """

    def __getattr__(self, name):
        import subprocess

        return getattr(subprocess, name)


subprocess = _Subprocess()

OFF = "TABSTOP_READER"  # "off" stops hooks from starting a reader; tests use it


def lock_path(db=None) -> Path:
    """The lock sits beside the store, so each store has its own reader.

    Given a connection it is that file's, not the default one.
    """
    file = db.execute("PRAGMA database_list").fetchone()[2] if db is not None else ""
    return Path(f"{file or paths.default_db_path()}.reader.lock")


def try_lock(db=None) -> int | None:
    """Take the reader lock without waiting.

    The lock lasts as long as the returned file stays open, and the system drops it if the process
    dies.
    """
    path = lock_path(db)
    # Under the test guard, refuse before the lock's folder or file is created beside a real store.
    paths.refuse_real_store(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if fcntl:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]  # Windows only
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
    """Tell whether a rebuild is under way or was killed before the reader brought the rows back:
    the raw mark in the store. Hooks then neither deliver nor acknowledge. Only the reader clears
    it, after recovery.
    """
    return meta.meta_value(db, "rebuilding") == 1


def recover(db) -> None:
    """Under the reader lock, once everything pending is read again, drop a killed rebuild's number
    map and clear its mark.
    """
    if rebuilding(db) and not pending(db, subagents=True):
        db.execute("DELETE FROM seq_keep")
        meta.set_meta(db, "rebuilding", 0)


def start(program: Path) -> bool:
    """Start a detached reader unless one is running.

    Any failure is swallowed: the hook must not notice, and the next hook tries again.
    """
    try:
        if os.environ.get(OFF) == "off" or running():
            return False
        subprocess.Popen(
            [sys.executable, str(program), "read"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return True
    except Exception:
        return False


def known_sources(db, subagents: bool) -> dict:
    known = {
        row["path"]: row
        for row in db.execute(
            "SELECT path, inode, seen_size, seen_mtime, unverified, read_to FROM sources"
        )
    }
    if subagents:
        known.update(
            {
                row["path"]: {**dict(row), "unverified": 0}
                for row in db.execute(
                    "SELECT path, inode, seen_size, seen_mtime, read_to FROM test_cursors"
                )
            }
        )
    return known


def unread(path: Path, stat: os.stat_result, row) -> tuple | None:
    """Return the sort key and listing of a file with something unread, or None when it is read."""
    if (
        row
        and (row["inode"], row["seen_size"], row["seen_mtime"])
        == (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        and not row["unverified"]
    ):
        return None
    left = max(0, stat.st_size - (row["read_to"] if row else 0))
    return (-stat.st_mtime_ns, path, stat.st_size, stat.st_mtime_ns, left)


def pending(db, deadline: float | None = None, subagents: bool = False) -> list[tuple] | None:
    """List what is not read yet, newest first, as (path, size, mtime, unread bytes).

    Sizes are the snapshot a sweep reads up to. Subagent files are listed only for the background
    reader (subagents=True), never for a hook.
    """
    from tabstop.hooks import catchup as hooks

    known = known_sources(db, subagents)
    found, seen = [], 0
    scope = store_scope.scope_folders(db)
    with one_read():  # a sweep asks about every file, so each answer is found once
        for root in (hooks.transcripts_root(), hooks.imports_root()):
            for path in itertools.chain(
                hooks.walk_transcripts(root), hooks.walk_subagents(root) if subagents else ()
            ):
                seen += 1
                if not store_scope.readable(db, path, scope):
                    continue
                if deadline is not None and seen % 64 == 1 and time.monotonic() > deadline:
                    return None  # an estimate that does not fit its time is no estimate
                try:
                    stat = path.stat()
                except OSError:
                    continue
                item = unread(path, stat, known.get(str(path)))
                if item:
                    found.append(item)
    from tabstop.ingest import codex  # loaded only by a sweep, never by a hook's start

    # Codex sessions the scope admits, from Codex's own list; subagent sessions are never admitted.
    for adm in codex.admissions(db):
        seen += 1
        if deadline is not None and seen % 64 == 1 and time.monotonic() > deadline:
            return None
        try:
            stat = os.lstat(adm.path)
        except OSError:
            continue
        item = unread(Path(adm.path), stat, known.get(adm.path))
        if item:
            found.append(item)
    return [
        (path, size, mtime, left)
        for _, path, size, mtime, left in sorted(found, key=lambda item: item[:2])
    ]


CATCHING_UP = "catching_up"  # set while the reader reads a backlog the way a command does
NEW_FIRST = 1  # its value while it reads what is new
HISTORY = 2  # then while it reads the history an update queued to be read again
STALL_SECONDS = 20  # a command stops following a reader whose backlog stops moving this long


def catch_up(db) -> None:
    """Read what is unread the way a command does, both passes, shared between worker processes when
    it is big, so a session or a command started meanwhile finds it read. The workers run at low
    priority: the person is working while this runs. What is new comes first and the history an
    update queued comes after it, so a command need wait only for the first."""
    from tabstop.hooks import catchup as hooks

    told = {"at": 0.0}

    def tell(done: int, total: int) -> None:
        if done == total or time.monotonic() - told["at"] >= 0.5:
            meta.set_meta(db, "backlog", total - done)
            told["at"] = time.monotonic()

    try:
        for mark, replays in ((NEW_FIRST, False), (HISTORY, True)):
            meta.set_meta(db, CATCHING_UP, mark)
            for root in (hooks.transcripts_root(), hooks.imports_root()):
                reader.read_all(
                    db, root, subagents=True, on_progress=tell, gentle=True, replays=replays
                )
    except (OSError, sqlite3.Error):
        pass  # the sweeps below read whatever is left, one file at a time
    finally:
        meta.set_meta(db, CATCHING_UP, 0)


def not_catching_up(db) -> None:
    """For whoever holds the reader lock and is not the reader: a mark left by a reader killed while
    catching up must not make a later command wait for it."""
    if meta.meta_value(db, CATCHING_UP) in (NEW_FIRST, HISTORY):
        meta.set_meta(db, CATCHING_UP, 0)


def follow(db, progress, clock=time.monotonic, nap=time.sleep, history: bool = False) -> None:
    """While the background reader catches up, show its progress instead of reading the same files
    again. Returns when it is done, gone or stuck, or, unless history is asked for, when only the
    history an update queued is left: the command then reads what is left itself, which is always
    safe, because every batch commits alone."""
    marks = (NEW_FIRST, HISTORY) if history else (NEW_FIRST,)
    left, total, moved = None, 0, clock()
    while running() and meta.meta_value(db, CATCHING_UP) in marks:
        now_left = meta.meta_value(db, "backlog") or 0
        if now_left != left:
            left, moved = now_left, clock()
        elif clock() - moved > STALL_SECONDS:
            return
        total = max(total, left)
        if total:
            progress(total - left, total)
        nap(0.25)


def sweeps(db) -> None:
    """Read each pending file up to the size it had when the sweep began, then look again.

    Growth after the snapshot waits for the next sweep.
    """
    last = None
    while True:
        todo = pending(db, subagents=True)
        assert todo is not None  # no deadline is given, so it always answers
        signature = [(str(path), size, mtime) for path, size, mtime, _ in todo]
        if not todo or signature == last:
            break  # nothing left, or a sweep that could not move anything
        last = signature
        left = sum(unread for *_, unread in todo)
        for path, size, mtime, unread in todo:
            meta.set_meta(db, "backlog", left)
            reader.read_file(
                db,
                path,
                snap=(size, mtime),
                mode="full",
                on_batch=lambda settled, unread=unread, left=left, size=size: meta.set_meta(
                    db, "backlog", max(0, left - unread + max(0, size - settled))
                ),
            )
            left -= unread
    meta.set_meta(db, "backlog", 0)


def run() -> int:
    """Be the reader if no other is: read everything pending, then leave."""
    fd = try_lock()
    if fd is None:
        return 0
    try:
        db = connection.connect()
        try:
            catch_up(db)
            sweeps(db)
            recover(db)
            from tabstop.ingest import repair

            with one_read():  # a repair asks about every source too, so each answer is found once
                repair.run(db)
        finally:
            db.close()
    finally:
        os.close(fd)
    return 0

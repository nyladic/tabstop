"""Read transcripts into the store, one file or all of them, and rebuild it."""

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from tabstop.core import safewalk
from tabstop.core.projects import one_read
from tabstop.core.safeopen import LinkedFile
from tabstop.core.slim import dataclass
from tabstop.ingest.transcript import OutOfTime

from . import migrations, parallel
from .batch import Prepared, commit_batch, prepare_batch, unchanged
from .errors import MissingTranscripts, RebuildBusy
from .meta import TOOL, set_meta
from .paths import codex_module, is_rollout, is_subagent_file
from .schema import DERIVED_TABLES
from .scope import Admission, readable, scope_folders
from .sources import BATCH_BYTES, EMPTY, read_subagent, replay_due
from .transactions import is_busy


def read_file(
    db: sqlite3.Connection,
    path: Path,
    now: datetime | None = None,
    snap: tuple[int, int] | None = None,
    mode: str = "full",
    on_batch=None,
) -> bool:
    """Bring the store up to date with one transcript, in batches that each commit, so a kill keeps
    the progress. snap is the (size, mtime) a sweep saw: reading stops there. Returns whether
    anything was stored.
    """
    if is_rollout(path):
        from tabstop.store import (
            codex_store,
        )  # a Codex rollout is read by the Codex reader, behind its own gate

        return codex_store.read_file(db, path, now, snap, mode, on_batch)
    if is_subagent_file(path):
        return read_subagent(db, path, snap, on_batch)
    stored = False
    state: dict = {}
    while True:
        result = read_batch(db, path, now, None, state, mode, snap)
        assert not isinstance(result, Outcome)  # only a strict read answers with an Outcome
        done, more = result
        stored = stored or done
        if done and on_batch:
            on_batch(state.get("at", (0, 0))[1])
        if not more:
            return stored


@dataclass
class Outcome:
    """What one strict read of one file came to, per file per poll. done: the file was read to its
    end as of the stat this read made (nothing left), whether or not anything was committed; more: a
    batch committed and bytes remain; busy or deadline: stopped early with bytes remaining; error: a
    failure to open or stat. A caller marks a file handled only when done is true."""

    done: bool = False
    more: bool = False
    busy: bool = False
    deadline: bool = False
    error: str = ""


def prepare_one(db, path, snap, mode, deadline, state, admission) -> Prepared | None:
    """Prepare the next batch of a file, passing the request's admission along when it has one."""
    extra = {} if admission is None else {"admission": admission}
    return prepare_batch(db, path, snap, mode, deadline, state, **extra)


def read_strict(
    db: sqlite3.Connection,
    path: Path,
    now: datetime | None,
    deadline: float | None,
    state: dict | None,
    mode: str,
    snap: tuple[int, int] | None,
    limit: int,
    *,
    admission: Admission | None = None,
) -> Outcome:
    """read_batch for a caller that must know what happened: the same preparing and committing, with
    busy and out-of-time told apart and every other database error raised, not stored as a failure
    of the file.
    """
    now = now or datetime.now(timezone.utc)
    state = {} if state is None else state
    try:
        for _ in range(8):
            # the batch size is carried in the state the preparation already takes
            state["limit"] = limit
            prepared = prepare_one(db, path, snap, mode, deadline, state, admission)
            if prepared is None:
                return Outcome(done=True)
            if commit_batch(db, path, prepared, now, deadline):
                state["at"] = (prepared.inode, prepared.scan.settled)
                return stored_outcome(prepared)
            state.clear()
        return Outcome(busy=True)  # the store kept moving under this read: try again next time
    except OutOfTime:
        return Outcome(deadline=True)
    except OSError as error:
        return Outcome(error=str(error))
    except sqlite3.OperationalError as error:
        if is_busy(error):
            return Outcome(busy=True)
        raise


def stored_outcome(prepared: Prepared) -> Outcome:
    """What a committed batch came to."""
    # the parser stopped at a line it could not read: the bytes after it are not read, which is
    # not the end of the file
    if prepared.scan.error:
        return Outcome(error=prepared.scan.error)
    return Outcome(done=not prepared.more, more=prepared.more)


def read_batch(
    db: sqlite3.Connection,
    path: Path,
    now: datetime | None = None,
    deadline: float | None = None,
    state: dict | None = None,
    mode: str = "full",
    snap: tuple[int, int] | None = None,
    strict: bool = False,
    limit: int = BATCH_BYTES,
    *,
    admission: Admission | None = None,
) -> tuple[bool, bool] | Outcome:
    """Read and store one batch of whole lines, all or nothing. Returns whether it stored and
    whether lines remain. Hashing and parsing happen before the write transaction; a batch the store
    moved past is dropped and prepared again. A half-read file records no seen size, so it still
    counts as unread. Failures are stored, never raised. With strict=True it returns an Outcome
    instead and raises every error that is not busy (see read_strict)."""
    if strict:
        return read_strict(db, path, now, deadline, state, mode, snap, limit, admission=admission)
    now = now or datetime.now(timezone.utc)
    state = {} if state is None else state
    stat = None
    try:
        for _ in range(8):
            prepared = prepare_one(db, path, snap, mode, deadline, state, admission)
            stat = stat or path.stat()
            if prepared is None:
                break
            if commit_batch(db, path, prepared, now, deadline):
                state["at"] = (prepared.inode, prepared.scan.settled)
                return True, prepared.more
            state.clear()
    except LinkedFile as error:  # refused on purpose, and said so where read errors show
        record_failure(db, path, 0, str(error), now)
    except (OSError, OutOfTime):
        pass
    except sqlite3.OperationalError as error:
        if "locked" not in str(error) and "busy" not in str(error):
            record_failure(db, path, stat.st_ino if stat else 0, str(error), now)
    except Exception as error:
        record_failure(db, path, stat.st_ino if stat else 0, str(error), now)
    return False, False


def record_failure(
    db: sqlite3.Connection, path: Path, inode: int, error: str, now: datetime
) -> None:
    """Remember why a file could not be stored, so it shows. If even this fails, the next read tries
    again.
    """
    try:
        db.execute(
            "UPDATE sources SET error = ?, read_at = ? WHERE path = ?",
            (f"could not store it ({error})", now.isoformat(), str(path)),
        )
        if not db.execute("SELECT 1 FROM sources WHERE path = ?", (str(path),)).fetchone():
            db.execute(
                "INSERT INTO sources (path, tool, session, folder, project, current_root, "
                "current_cwd, turn, inode, head, read_to, seen_size, "
                "seen_mtime, read_at, error) VALUES (?,?,?,?,?,?,?,0,?,?,0,0,0,?,?)",
                (
                    str(path),
                    TOOL,
                    path.stem,
                    "",
                    "",
                    "",
                    "",
                    inode,
                    EMPTY,
                    now.isoformat(),
                    f"could not store it ({error})",
                ),
            )
    except (OSError, sqlite3.Error):
        pass


def transcript_paths(root: Path) -> list[Path]:
    """List main session files. Subagents live deeper, so they are never picked up."""
    return sorted(safewalk.walk_transcripts(root))


def read_all(
    db: sqlite3.Connection,
    root: Path,
    now: datetime | None = None,
    subagents: bool = False,
    on_progress=None,
    gentle: bool = False,
    replays: bool = True,
) -> None:
    """Catch up on every main transcript the user turned Tabstop on for. A file that has gone keeps
    what was already read from it. Subagent files are read only when asked (a rebuild), for their
    test commands: the background reader does it otherwise. on_progress, when given, is told the
    bytes read so far and the bytes this read has to do. gentle runs any worker processes at low
    priority, for the background reader. replays=False leaves the files an update queued to be
    read again from their start (see history_left) for the background reader, and reads the rest;
    with replays it first queues what an update still owes (migrations.relist).
    """
    from tabstop.hooks import catchup
    from tabstop.store import runmeta, runpass

    if replays:
        migrations.relist(db)  # what an update owes is queued before the queue is read
    runmeta.drop_gone(db)
    scope = scope_folders(db)
    with one_read():
        runmeta.drop_outside(db, scope)
        queued = (
            set() if replays else {row[0] for row in db.execute("SELECT path FROM agent_replay")}
        )
        todo = [
            path
            for path in [
                *transcript_paths(root),
                *(catchup.walk_subagents(root) if subagents else []),
            ]
            if not (is_subagent_file(path) and str(path) in queued)
            and not already_read(db, path)
            and readable(db, path, scope)
        ]
        left = {path: unread_bytes(db, path, str(path) not in queued) for path in todo}
        tally = Tally(on_progress, total_of(left))
        if tally.total:
            tally.tell()  # the size of the read is known before its first batch
        if (
            tally.total >= parallel.PARALLEL_FROM
            and parallel.workers() > 1
            and parallel.read(db, todo, left, now, tally, gentle)
        ):
            return
        if tally.done:  # workers read part of it before one of them died: count what is left
            left = {path: unread_bytes(db, path, str(path) not in queued) for path in todo}
            tally = Tally(on_progress, total_of(left))
        for path in todo:
            notes_from, notes, runs_left = left.get(path, (0, 0, 0))
            tally.follow(notes_from, notes)
            read_file(db, path, now, on_batch=tally.moved if on_progress else None)
            tally.finish()
            if runs_left is not None and not is_subagent_file(path) and not is_rollout(path):
                tally.follow(agent_start(db, path), runs_left)
                runpass.read_runs(db, path, tally.moved if on_progress else None)
                tally.finish()


class Tally:
    """Bytes read so far against the bytes one read has to do, told to a progress line."""

    def __init__(self, report, total: int):
        self.report, self.total, self.done = report, total, 0
        self.base, self.start, self.limit = 0, 0, 0

    def follow(self, start: int, limit: int) -> None:
        """Count a cursor that starts at `start` and has at most `limit` bytes to go."""
        self.base, self.start, self.limit = self.done, start, limit

    def moved(self, at: int) -> None:
        self.done = self.base + min(max(at - self.start, 0), self.limit)
        self.tell()

    def finish(self) -> None:
        self.done = self.base + self.limit
        self.tell()

    def moved_by(self, count: int) -> None:
        """Count bytes a worker read, for a read shared between processes."""
        self.done += count
        self.tell()

    def tell(self) -> None:
        if self.report:
            self.report(self.done, self.total)


def total_of(left: dict) -> int:
    return sum(notes + (runs or 0) for _, notes, runs in left.values())


def history_left(db: sqlite3.Connection) -> int:
    """About how many bytes of the files an update queued to be read again from their start are
    still to read: their sizes when they were queued, at least one byte each, so a queue of empty
    files still counts."""
    return db.execute("SELECT COALESCE(SUM(MAX(size, 1)), 0) FROM agent_replay").fetchone()[0]


def unread_bytes(
    db: sqlite3.Connection, path: Path, runs: bool = True
) -> tuple[int, int, int | None]:
    """How much of a transcript is left to read: where its notes pass starts, the bytes it has left,
    and the bytes its agent runs pass has left (None when that pass is left for later)."""
    seen = stat_of(path)
    if seen is None:
        return 0, 0, 0
    table = "test_cursors" if is_subagent_file(path) else "sources"
    row = db.execute(f"SELECT inode, read_to FROM {table} WHERE path = ?", (str(path),)).fetchone()
    again = is_subagent_file(path) and replay_due(db, path)  # queued by an upgrade: read from 0
    start = row["read_to"] if row and row["inode"] == seen.st_ino and not again else 0
    notes = max(seen.st_size - start, 0)
    if is_subagent_file(path) or is_rollout(path):
        return start, notes, 0
    if not runs:
        return start, notes, None
    return start, notes, max(seen.st_size - agent_start(db, path), 0)


def agent_start(db: sqlite3.Connection, path: Path) -> int:
    """Where the agent cursor of a main transcript stands, 0 before its first read."""
    row = db.execute("SELECT read_to FROM agent_cursors WHERE path = ?", (str(path),)).fetchone()
    return row["read_to"] if row else 0


def already_read(db: sqlite3.Connection, path: Path) -> bool:
    """Whether a transcript read before is exactly as the last read left it, so there is nothing to
    open and the scope need not be asked again. A main transcript needs its notes and its agent runs
    read to the end, a subagent file its test commands.

    A file never read is not looked at here: its scope is decided first, from its folder name.
    """
    if (
        is_rollout(path)
        or db.execute("SELECT 1 FROM agent_replay WHERE path = ?", (str(path),)).fetchone()
    ):
        return False
    if is_subagent_file(path):
        from tabstop.store import runmeta, runs

        row = db.execute(
            "SELECT inode, seen_size, seen_mtime FROM test_cursors WHERE path = ?", (str(path),)
        ).fetchone()
        run = db.execute(
            "SELECT hidden, meta_stamp FROM agent_runs WHERE run_id = ?",
            (runs.run_key(*runs.child_names(path)),),
        ).fetchone()
        seen = stat_of(path) if row and run else None
        return (
            seen is not None
            and tuple(row) == (seen.st_ino, seen.st_size, seen.st_mtime_ns)
            and not run["hidden"]
            and run["meta_stamp"] == runmeta.meta_stamp(path)
        )
    row = db.execute("SELECT * FROM sources WHERE path = ?", (str(path),)).fetchone()
    cursor = db.execute(
        "SELECT inode, read_to, seen_mtime FROM agent_cursors WHERE path = ?", (str(path),)
    ).fetchone()
    seen = stat_of(path) if row and cursor else None
    return (
        seen is not None
        and unchanged(row, seen, (seen.st_size, seen.st_mtime_ns), "full")
        and tuple(cursor) == (seen.st_ino, seen.st_size, seen.st_mtime_ns)
    )


def stat_of(path: Path) -> os.stat_result | None:
    try:
        return os.stat(path)
    except OSError:
        return None


def rebuild(db: sqlite3.Connection, root: Path, force: bool = False) -> None:
    """Throw away everything derived and read again. The user's actions are kept and re-applied.

    The result equals what incremental reads built only when transcripts only ever grew, the folders
    attribution read are as they were, and no ignore was added after the rows were read. Otherwise
    reads keep history a rebuild cannot.
    """
    missing = [
        row["path"]
        for row in db.execute("SELECT path FROM sources UNION SELECT path FROM test_cursors")
        if (
            (codex_module().home_of(db, row["path"]) is None or not Path(row["path"]).exists())
            if is_rollout(row["path"])
            else not Path(row["path"]).exists()
        )
    ]  # a Codex file is looked at only inside a consented home
    if missing and not force:
        raise MissingTranscripts(
            f"{len(missing)} transcripts are gone, so a rebuild would lose them"
        )
    from tabstop.ingest import (
        reader,
    )  # a rebuild holds the reader lock, so a mark left by a killed one can be told from a live one

    lock = reader.try_lock(db)
    if lock is None:
        raise RebuildBusy("A reader or another rebuild is running, so nothing was changed")
    try:
        reader.not_catching_up(db)
        db.execute("BEGIN IMMEDIATE")
        set_meta(db, "rebuilding", 1)
        db.execute("UPDATE meta SET value = value + 1 WHERE key = 'rebuild_generation'")
        # Items keep the number they had, so no session cursor has to move and nothing undelivered
        # is acknowledged.
        db.execute(
            "INSERT OR IGNORE INTO seq_keep SELECT 'n|' || session || '|' || event_ref || '|' || "
            "position, seq FROM note_rows"
        )
        db.execute(
            "INSERT OR IGNORE INTO seq_keep SELECT 'p|' || session || '|' || event_ref || '|' || "
            "kind || '|' || detail, seq FROM problems"
        )
        for table in DERIVED_TABLES:
            # notes added by command or brought by a bundle have no transcript to read again, so
            # they stay
            kept = (
                " WHERE session NOT LIKE 'add-%' AND session NOT LIKE 'imp-%'"
                if table in ("event_rows", "note_rows")
                else ""
            )
            if table == "project_paths":
                kept = " WHERE project NOT IN (SELECT project FROM gate_events)"
            db.execute(f"DELETE FROM {table}{kept}")
        db.execute("DELETE FROM agent_runs WHERE hidden NOT IN (1)")
        db.execute("INSERT INTO events_search (events_search) VALUES ('delete-all')")
        db.execute(
            "INSERT INTO events_search (rowid, text) "
            "SELECT id, text FROM event_rows WHERE text != ''"
        )
        # the rows kept above came from no transcript, so the folders they ran in are restored from
        # them, in this transaction: status finds a project through these two tables
        db.execute("INSERT OR IGNORE INTO folders SELECT DISTINCT cwd FROM event_rows")
        db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) "
            "SELECT DISTINCT root, project FROM event_rows WHERE root != ''"
        )
        db.execute("COMMIT")
        read_all(db, root, subagents=True)
        from tabstop.store import codex_store

        codex_store.read_all(db)
        db.execute("DELETE FROM seq_keep")
        set_meta(
            db,
            "rebuilding",
            0,
            # still holding the lock, so no other rebuild's mark is cleared. A failed rebuild
            # keeps its mark for the reader to recover
        )
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")
        os.close(lock)

"""Open the store: private files, WAL mode and the schema version."""

import contextlib
import os
import sqlite3
import time
from pathlib import Path

from . import checkpoint
from .errors import Outdated, SchemaMismatch
from .migrations import ensure_tables, migrate, refuse_development_shape, settled
from .paths import data_folder, default_db_path, refuse_real_store
from .schema import READABLE_FROM, SCHEMA_VERSION
from .transactions import LOCK_WAIT_MS

WAL_WAIT_SECONDS = 30


def use_wal(db: sqlite3.Connection, wait: float = WAL_WAIT_SECONDS) -> None:
    """Switch to WAL, waiting for other starters, because SQLite does not wait by itself for this
    one step.
    """
    deadline = time.monotonic() + wait
    while True:
        try:
            db.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def make_private(path: Path) -> None:
    """Close the store to other accounts before any text is written, because it holds whole
    conversations.
    """
    home_store = data_folder()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.parent == home_store:
        os.chmod(path.parent, 0o700)
    # An existing store is never opened here: closing any descriptor of it would drop the locks
    # that the process's other connections hold on it.
    with contextlib.suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    if path.exists():
        os.chmod(path, 0o600)
    for log in (Path(f"{path}-wal"), Path(f"{path}-shm")):
        # SQLite removes these when another process closes the last connection, at any moment
        with contextlib.suppress(FileNotFoundError):
            os.chmod(log, 0o600)


def connect(
    path: Path | None = None, wait: float = 30, deadline: float | None = None
) -> sqlite3.Connection:
    """Open the store, creating it the first time, and refuse one made by another version. A lock is
    waited on for wait seconds.
    """
    path = Path(path or default_db_path())
    refuse_real_store(path)
    make_private(path)
    bounded = deadline is not None
    deadline = deadline if deadline is not None else time.monotonic() + wait
    db = sqlite3.connect(path, isolation_level=None, timeout=wait)
    db.row_factory = sqlite3.Row

    def wait_only_for_the_time_left() -> float:
        """Set every operation's lock wait from one absolute deadline, not a fresh allowance."""
        left = max(deadline - time.monotonic(), 0.001)
        db.execute(f"PRAGMA busy_timeout = {max(1, int(left * 1000))}")
        return left

    use_wal(db, min(wait_only_for_the_time_left(), WAL_WAIT_SECONDS))
    db.execute("PRAGMA secure_delete = ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        wait_only_for_the_time_left()
        version = migrate(db)
    else:
        try:  # a store already at this schema is checked too: its shape is not taken on trust
            refuse_development_shape(db, version)
        except BaseException:
            db.close()
            raise
    if version not in (0, SCHEMA_VERSION):
        db.close()
        raise SchemaMismatch(
            f"This store is from a newer Tabstop (schema {version}, and this one reads "
            f"{SCHEMA_VERSION}). Install the matching Tabstop, or move this file aside to start "
            f"a new store.\n{path}"
        )
    wait_only_for_the_time_left()
    ensure_tables(db)
    checkpoint.settle(db)  # an erase that could not truncate the journal left a mark to retry
    if not bounded:
        finish_erase(db)
    if bounded:
        wait_only_for_the_time_left()  # a hook's statements never wait past its own deadline
    else:
        db.execute(f"PRAGMA busy_timeout = {LOCK_WAIT_MS}")
    return db


def finish_erase(db: sqlite3.Connection) -> None:
    """Finish an erase that was cut off after its record committed and before the files kept
    outside the store were blanked. Whoever opens the store does it, so no command leaves them."""
    from . import actions
    from .importfiles import scrub_imports
    from .meta import meta_value

    if meta_value(db, actions.FILES_OWED):
        actions.settle_files(db, scrub_imports)


WRITES = {
    getattr(sqlite3, name)
    for name in dir(sqlite3)
    if name.startswith(("SQLITE_CREATE_", "SQLITE_DROP_"))
    or name in ("SQLITE_INSERT", "SQLITE_UPDATE", "SQLITE_DELETE", "SQLITE_ALTER_TABLE")
    or name in ("SQLITE_REINDEX", "SQLITE_ANALYZE", "SQLITE_ATTACH", "SQLITE_DETACH")
}
# pragmas that change the file, which a reader may not run, with a value or without one
CHANGING_PRAGMAS = {"user_version", "schema_version", "application_id", "journal_mode"}
CHANGING_PRAGMAS |= {"auto_vacuum", "page_size", "writable_schema"}
ALWAYS_CHANGING = {"incremental_vacuum", "wal_checkpoint", "optimize"}


def reads_only(action: int, first, second, database, _trigger) -> int:
    """An authorizer that lets a connection read the store and write only its temporary tables."""
    if action == sqlite3.SQLITE_UPDATE and first == "sqlite_master" and database == "main":
        # SQLite before 3.41 reports declaring a table-valued function's table, such as
        # json_each's on first use, as updates of main.sqlite_master. A real schema change still
        # needs a CREATE, DROP or ALTER action or writable_schema, which are refused.
        return sqlite3.SQLITE_OK
    if action in WRITES and database != "temp":
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA:
        name = (first or "").lower()
        if name in ALWAYS_CHANGING or (second is not None and name in CHANGING_PRAGMAS):
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def read_only(path: Path | None = None, deadline: float | None = None) -> sqlite3.Connection | None:
    """Open the store for reading alone, so nothing can write it. None when it holds no store yet.

    A store this version would first change, by a schema move or a repair, raises Outdated, and a
    newer one raises SchemaMismatch. Lock waits end at `deadline`, a time.monotonic() value.
    """
    path = Path(path or default_db_path())
    refuse_real_store(path)
    if not path.is_file():
        return None
    left = max((deadline - time.monotonic()) if deadline is not None else 30, 0.001)
    # The authorizer refuses every write to the store and allows the temporary tables a call
    # builds.
    if hasattr(sqlite3.Connection, "setconfig"):
        db = sqlite3.connect(path, isolation_level=None, timeout=left)
        # a log another process wrote stays where it is when this one closes, even one written
        # after this open, so the store file keeps its bytes (an empty log may stay behind)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)  # type: ignore[attr-defined]  # 3.12+
    else:  # before Python 3.12, only a read-only open keeps a log out of the file
        db = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None, timeout=left
        )
    db.row_factory = sqlite3.Row
    db.set_authorizer(reads_only)
    db.execute(f"PRAGMA busy_timeout = {max(1, int(left * 1000))}")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        db.close()
        return None
    if version > SCHEMA_VERSION:
        db.close()
        raise SchemaMismatch(f"this store is from a newer Tabstop (schema {version})")
    if version < READABLE_FROM or not settled(db):
        db.close()
        raise Outdated(f"this store is at schema {version}")
    return db

# The schema-9 store module exactly as it was before schema 10, kept so a test can run the real old opener.
"""Keep Tabstop's local SQLite store: read transcripts into it once, and record the user's actions."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat as stat_module
import sqlite3
import time
from functools import lru_cache

from tabstop.core.notes import parse_reply
from tabstop.core.projects import EVERYTHING, Scope, claude_home, has_our_hook, event_in_scope, is_ignored, is_inside, locate, maybe_holds, project_id, project_root
from tabstop.core import testruns
from tabstop.ingest import codex
from tabstop.ingest.transcript import Counts, OutOfTime, scan_claude, without_footer
from tabstop.hooks import catchup

SCHEMA_VERSION = 9
CODEX_TABLES = (
    "CREATE TABLE IF NOT EXISTS codex_homes (path TEXT PRIMARY KEY, home_id TEXT NOT NULL, consented INTEGER NOT NULL DEFAULT 1)",
    "CREATE TABLE IF NOT EXISTS codex_erased (fingerprint TEXT PRIMARY KEY)",
    "CREATE TABLE IF NOT EXISTS codex_sources (path TEXT PRIMARY KEY, fmt TEXT NOT NULL DEFAULT '', draining INTEGER NOT NULL DEFAULT 0, "
    "here_valid INTEGER NOT NULL DEFAULT 0, real_messages INTEGER NOT NULL DEFAULT 0, injected_messages INTEGER NOT NULL DEFAULT 0, "
    "skipped_oversized INTEGER NOT NULL DEFAULT 0, partial INTEGER NOT NULL DEFAULT 0)")
SAMPLE_BYTES = 64 * 1024
HASH_CHUNK = 1 << 20
WAL_WAIT_SECONDS = 30
TOOL = "claude"
SCHEMA_2 = """
CREATE TABLE sources (
    path TEXT PRIMARY KEY, tool TEXT NOT NULL, session TEXT NOT NULL, folder TEXT NOT NULL,
    project TEXT NOT NULL, current_root TEXT NOT NULL, current_cwd TEXT NOT NULL, turn INTEGER NOT NULL, inode INTEGER NOT NULL, head TEXT NOT NULL,
    read_to INTEGER NOT NULL, seen_size INTEGER NOT NULL, seen_mtime INTEGER NOT NULL, read_at TEXT NOT NULL, error TEXT NOT NULL
);
CREATE TABLE project_paths (path TEXT PRIMARY KEY, project TEXT NOT NULL);
CREATE TABLE event_rows (
    id INTEGER PRIMARY KEY, ref TEXT NOT NULL, session TEXT NOT NULL, project TEXT NOT NULL, root TEXT NOT NULL,
    cwd TEXT NOT NULL, turn INTEGER NOT NULL, hidden INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL,
    who TEXT NOT NULL CHECK (who IN ('you', 'ai')),
    how TEXT NOT NULL CHECK (how IN ('typed', 'picked', 'asked', 'reply')),
    text TEXT NOT NULL, byte INTEGER NOT NULL, UNIQUE (session, ref)
);
CREATE VIRTUAL TABLE events_search USING fts5(text);
CREATE TABLE note_rows (
    session TEXT NOT NULL, event_ref TEXT NOT NULL, position INTEGER NOT NULL, ref TEXT NOT NULL, project TEXT NOT NULL,
    named TEXT NOT NULL, type TEXT NOT NULL CHECK (type IN ('state', 'decided', 'open', 'done', 'rule')),
    text TEXT NOT NULL, target TEXT NOT NULL, at TEXT NOT NULL,
    PRIMARY KEY (session, event_ref, position)
);
CREATE TABLE work (
    session TEXT NOT NULL, ref TEXT NOT NULL, turn INTEGER NOT NULL, project TEXT NOT NULL, cwd TEXT NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL, byte INTEGER NOT NULL, PRIMARY KEY (session, ref)
);
CREATE TABLE ignored (path TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE actions (
    id INTEGER PRIMARY KEY, ref TEXT NOT NULL, at TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('forget', 'unforget', 'erase', 'done', 'reopen'))
);
CREATE TABLE problems (
    id INTEGER PRIMARY KEY, session TEXT NOT NULL, event_ref TEXT NOT NULL, kind TEXT NOT NULL,
    detail TEXT NOT NULL, at TEXT NOT NULL, UNIQUE (session, event_ref, kind, detail)
);
CREATE VIEW events AS SELECT * FROM event_rows WHERE hidden = 0;
CREATE VIEW notes AS SELECT n.*, e.turn AS turn FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref WHERE e.hidden = 0
"""
REPORT_SCHEMA = """
CREATE TABLE reports (
    id INTEGER PRIMARY KEY, project TEXT NOT NULL, name TEXT NOT NULL, day TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
    fingerprint TEXT NOT NULL, facts TEXT NOT NULL, points TEXT, coverage TEXT NOT NULL, model TEXT NOT NULL, made_at TEXT NOT NULL,
    final INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT 'local', workspace TEXT NOT NULL DEFAULT 'personal', private INTEGER NOT NULL DEFAULT 1,
    UNIQUE (project, day)
);
CREATE TABLE report_deps (
    report INTEGER NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('event', 'note', 'folder')), value TEXT NOT NULL,
    session TEXT, turn INTEGER, event TEXT, identity TEXT
);
CREATE INDEX report_deps_value ON report_deps (value);
CREATE INDEX report_deps_turn ON report_deps (session, turn);
CREATE INDEX report_deps_report ON report_deps (report)
"""

# Room for teams later, and nothing reads these yet. Everything is local and private unless a later feature opts a row in.
# owner and workspace are placeholders: a server would stamp them from the login, never trusting the client.
FIELDS = ("owner TEXT NOT NULL DEFAULT 'local'", "workspace TEXT NOT NULL DEFAULT 'personal'", "private INTEGER NOT NULL DEFAULT 1")
FIELD_TABLES = ("event_rows", "note_rows", "problems")

DERIVED_TABLES = ("scope_skips", "codex_sources", "sources", "source_ranges", "project_paths", "event_rows", "note_rows", "work", "problems", "test_runs", "pending_tests", "test_cursors")


class SchemaMismatch(Exception):
    """The store was made by a different version of Tabstop."""


class UnknownRef(Exception):
    """An action named something the store does not hold, or an erased item."""

    next_step = "Find IDs with: tabstop status <project> or tabstop search <words>"


class RebuildBusy(Exception):
    """Another reader or rebuild holds the reader lock, so a rebuild cannot start."""


class MissingTranscripts(Exception):
    """A rebuild would lose sessions whose transcripts no longer exist."""


LEGACY_NAME = "oldname"  # what this product was called before Tabstop; its data folder is moved once, never deleted after a copy


def data_folder() -> Path:
    return Path.home() / ".local" / "share" / "tabstop"


class RealStoreInTest(Exception):
    """A test run tried to open the real Tabstop or Oldname data folder."""


class LegacyMoveFailed(Exception):
    """The Oldname folder could not be moved, so no store is opened: a fresh one would hide the old data."""


class MoveFailed(str):
    """The message migrate_legacy_home returns when the move failed, so a caller can tell it from 'Moved ...'."""


def refuse_real_store(*paths: Path) -> None:
    """While tests run (TABSTOP_TEST_GUARD), raise before touching anything if a path leads into the real home's data folders.
    Only path lookups (realpath) happen before the check."""
    real = os.environ.get("TABSTOP_TEST_REAL_HOME")
    if not os.environ.get("TABSTOP_TEST_GUARD") or not real:
        return
    protected = [os.path.realpath(os.path.join(real, ".local", "share", name)) for name in ("tabstop", LEGACY_NAME)]
    for path in paths:
        target = os.path.realpath(path)
        if any(target == folder or target.startswith(folder + os.sep) for folder in protected):
            raise RealStoreInTest(f"a test tried to use the real store at {target}")


def legacy_notice() -> str:
    """One line for the command line when Oldname data sits unmoved beside an existing Tabstop folder. It only looks at what exists."""
    if os.environ.get("TABSTOP_DB"):
        return ""
    new = data_folder()
    refuse_real_store(new, new.with_name(LEGACY_NAME))
    try:
        os.lstat(new)
        os.lstat(new.with_name(LEGACY_NAME) / f"{LEGACY_NAME}.db")
    except OSError:
        return ""
    return ("Your Oldname data in ~/.local/share/oldname was not moved, because ~/.local/share/tabstop already exists. "
            "Tabstop is using ~/.local/share/tabstop. To use your Oldname data instead, move ~/.local/share/tabstop aside and run tabstop again.")


def migrate_legacy_home() -> str:
    """Move an old Oldname data folder to Tabstop's once: only when the old one exists and the new one doesn't, and never when the
    store is placed by TABSTOP_DB. A rename keeps everything in one step. If it fails, nothing is changed and a MoveFailed message
    is returned: no copy, because a half copy beside a fresh store is worse than telling the person. Returns one line saying what
    happened, or nothing when there was nothing to do."""
    if os.environ.get("TABSTOP_DB"):
        return ""  # the store is placed elsewhere: neither data folder is touched
    old, new = data_folder().with_name(LEGACY_NAME), data_folder()
    refuse_real_store(old, new)
    if new.exists() or not old.is_dir():
        return ""
    try:
        os.rename(old, new)
    except FileNotFoundError:
        return ""  # another Tabstop process moved it first
    except OSError as error:
        return MoveFailed(f"Could not move your Oldname data from {tilde(old)} to {tilde(new)} ({error.strerror or error}). "
                          "Nothing was changed; move the folder yourself, then run tabstop again.")
    for suffix in ("", "-wal", "-shm", ".reader.lock"):
        before, after = new / f"{LEGACY_NAME}.db{suffix}", new / f"tabstop.db{suffix}"
        try:
            if before.exists() and not after.exists():
                os.replace(before, after)
        except OSError:
            pass  # the store keeps its old file name and Tabstop starts a new one beside it; the old file is untouched
    return f"Moved your Oldname data from {tilde(old)} to {tilde(new)}."


def tilde(path: Path) -> str:
    home = str(Path.home())
    return "~" + str(path)[len(home):] if str(path).startswith(home + "/") else str(path)


def default_db_path() -> Path:
    """Use TABSTOP_DB when set, so tests and experiments can never touch the real store."""
    return Path(os.environ.get("TABSTOP_DB") or data_folder() / "tabstop.db")


def use_wal(db: sqlite3.Connection, wait: float = WAL_WAIT_SECONDS) -> None:
    """Switch to WAL, waiting for other starters, because SQLite does not wait by itself for this one step."""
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
    """Close the store to other accounts before any text is written, because it holds whole conversations."""
    home_store = data_folder()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.parent == home_store:
        os.chmod(path.parent, 0o700)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    for file in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        if file.exists():
            os.chmod(file, 0o600)


EVENT_INDEXES = """
CREATE INDEX IF NOT EXISTS events_typed ON event_rows (project, who, at, byte);
CREATE INDEX IF NOT EXISTS events_sessions ON event_rows (project, session, at);
CREATE INDEX IF NOT EXISTS events_ref ON event_rows (ref)
"""


def connect(path: Path | None = None, wait: float = 30, deadline: float | None = None) -> sqlite3.Connection:
    """Open the store, creating it the first time, and refuse one made by another version. A lock is waited on for wait seconds."""
    explicit = path
    path = Path(path or default_db_path())
    refuse_real_store(path)
    if explicit is None:
        failed = migrate_legacy_home()  # silent here: a hook may be the first to run; the command line says it in run()
        if isinstance(failed, MoveFailed):
            raise LegacyMoveFailed(str(failed))
    make_private(path)
    deadline = deadline if deadline is not None else time.monotonic() + wait
    db = sqlite3.connect(path, isolation_level=None, timeout=wait)
    db.row_factory = sqlite3.Row

    def wait_only_for_the_time_left() -> float:
        """Set every operation's lock wait from one absolute deadline, not from a fresh allowance."""
        left = max(deadline - time.monotonic(), 0.001)
        db.execute(f"PRAGMA busy_timeout = {max(1, int(left * 1000))}")
        return left

    use_wal(db, min(wait_only_for_the_time_left(), WAL_WAIT_SECONDS))
    db.execute("PRAGMA secure_delete = ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        wait_only_for_the_time_left()
        db.execute("BEGIN IMMEDIATE")
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in SCHEMA_2.split(";"):
                    db.execute(statement)
            if version in (0, 2):
                upgrade(db)
            moved = version in (2, 3)
            if version in (0, 2, 3):
                share_search_text(db)
            if version in (0, 2, 3, 4):
                upgrade_5(db)
            if version in (0, 2, 3, 4, 5):
                upgrade_6(db)
            if version in (0, 2, 3, 4, 5, 6):
                upgrade_7(db)
            if version in (0, 2, 3, 4, 5, 6, 7):
                upgrade_8(db, fresh=version == 0)
            if version in (0, 2, 3, 4, 5, 6, 7, 8):
                upgrade_9(db)
                version = SCHEMA_VERSION if version else 0
        except BaseException:
            db.close()  # an open transaction rolls back on close: a failed step leaves the schema, the rows and the version as they were
            raise
        db.execute("COMMIT")
        if moved:
            db.execute("VACUUM")
    if version not in (0, SCHEMA_VERSION):
        db.close()
        raise SchemaMismatch(f"{path} is schema {version}, this Tabstop needs {SCHEMA_VERSION}")
    wait_only_for_the_time_left()
    db.execute(SKIPS)
    for statement in CODEX_TABLES:
        db.execute(statement)
    for statement in EVENT_INDEXES.split(";"):
        db.execute(statement)
    normalize_stored(db)
    db.execute(f"PRAGMA busy_timeout = {LOCK_WAIT_MS}")
    return db


def upgrade(db: sqlite3.Connection) -> None:
    """Schema 2 to 3, inside the caller's transaction: saved reports, and the fields teams will need. Every row stays."""
    for statement in REPORT_SCHEMA.split(";"):
        db.execute(statement)
    for table in FIELD_TABLES:
        for field in FIELDS:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {field}")


SOURCE_COLUMNS = ("verified_to INTEGER NOT NULL DEFAULT 0", "unverified INTEGER NOT NULL DEFAULT 0",
                  "sample_head TEXT NOT NULL DEFAULT ''", "sample_tail TEXT NOT NULL DEFAULT ''",
                  "n_user_texts INTEGER NOT NULL DEFAULT 0", "n_origins INTEGER NOT NULL DEFAULT 0",
                  "n_conversation INTEGER NOT NULL DEFAULT 0", "n_bytes INTEGER NOT NULL DEFAULT 0", "from_start INTEGER NOT NULL DEFAULT 0")


def upgrade_5(db: sqlite3.Connection) -> None:
    """Schema 4 to 5, inside the caller's transaction: the reader's marks and counters, one delivery counter and the
    delivery cursors. Every row stays, and every old head was a full-prefix hash, so old rows start verified."""
    if any(column["name"] == "verified_to" for column in db.execute("PRAGMA table_info(sources)")):
        db.execute("PRAGMA user_version = 5")
        return
    for column in SOURCE_COLUMNS:
        db.execute(f"ALTER TABLE sources ADD COLUMN {column}")
    db.execute("UPDATE sources SET verified_to = read_to")
    db.execute("ALTER TABLE note_rows ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
    db.execute("ALTER TABLE problems ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
    db.execute("UPDATE note_rows SET seq = rowid")
    top = db.execute("SELECT COALESCE(MAX(seq), 0) FROM note_rows").fetchone()[0]
    db.execute("UPDATE problems SET seq = id + ?", (top,))
    top = db.execute("SELECT COALESCE(MAX(seq), ?) FROM problems", (top,)).fetchone()[0]
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
    db.execute("INSERT INTO meta (key, value) VALUES ('seq', ?), ('rebuild_generation', 0)", (top,))
    db.execute("CREATE TABLE delivered (session TEXT PRIMARY KEY, seq INTEGER NOT NULL)")
    db.execute("CREATE TABLE source_ranges (path TEXT NOT NULL, begin INTEGER NOT NULL, end INTEGER NOT NULL, digest TEXT NOT NULL, PRIMARY KEY (path, begin))")
    db.execute("CREATE TABLE seq_keep (key TEXT PRIMARY KEY, seq INTEGER NOT NULL)")
    db.execute("PRAGMA user_version = 5")


def upgrade_6(db: sqlite3.Connection) -> None:
    """Schema 5 to 6, inside the caller's transaction: a row may be a script's prompt (how = 'script'). Only the CHECK is
    relaxed, so no row changes and the table is not rebuilt."""
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name = 'event_rows'").fetchone()[0]
    if "'script'" not in sql:
        changed = sql.replace("'typed', 'picked'", "'typed', 'script', 'picked'")
        assert changed != sql, "event_rows check not found"
        version = db.execute("PRAGMA schema_version").fetchone()[0]
        db.execute("PRAGMA writable_schema = ON")
        db.execute("UPDATE sqlite_master SET sql = ? WHERE name = 'event_rows'", (changed,))
        db.execute(f"PRAGMA schema_version = {version + 1}")
        db.execute("PRAGMA writable_schema = OFF")
    db.execute("PRAGMA user_version = 6")


def upgrade_7(db: sqlite3.Connection) -> None:
    """Schema 6 to 7, inside the caller's transaction: test runs, and the calls waiting for their results. Every row stays. A store
    with nothing read yet has no history to repair, so it starts with the repair done."""
    db.execute("CREATE TABLE IF NOT EXISTS test_runs (id INTEGER PRIMARY KEY, project TEXT NOT NULL, session TEXT NOT NULL, ref TEXT NOT NULL UNIQUE, "
               "event_ref TEXT NOT NULL, at TEXT NOT NULL, command TEXT NOT NULL, "
               "result TEXT NOT NULL CHECK (result IN ('passed', 'failed', 'output says passed', 'output says failed', 'unclear')), "
               "source TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL DEFAULT '', root TEXT NOT NULL DEFAULT '')")
    db.execute("CREATE TABLE IF NOT EXISTS test_cursors (path TEXT PRIMARY KEY, inode INTEGER NOT NULL, read_to INTEGER NOT NULL, seen_size INTEGER NOT NULL, seen_mtime INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS pending_tests (ref TEXT PRIMARY KEY, session TEXT NOT NULL, event_ref TEXT NOT NULL, at TEXT NOT NULL, command TEXT NOT NULL, "
               "runner TEXT NOT NULL, alone INTEGER NOT NULL, marker INTEGER NOT NULL, cwd TEXT NOT NULL, root TEXT NOT NULL, source TEXT NOT NULL)")
    if not any(db.execute("SELECT 1 FROM sources LIMIT 1")):
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('repair_7', 1)")
    db.execute("PRAGMA user_version = 7")


def upgrade_8(db: sqlite3.Connection, fresh: bool = False) -> None:
    """Schema 7 to 8, inside the caller's transaction: the folders Tabstop may read. A new store reads nothing until the user installs.
    An older store keeps reading where its hooks already are: everywhere when Claude Code's own settings hold a hook, and each
    folder whose own settings do, which may be a project's root or any folder a stored session worked in below it. Every row stays."""
    db.execute("CREATE TABLE IF NOT EXISTS read_scope (path TEXT PRIMARY KEY, at TEXT NOT NULL)")
    db.execute(SKIPS)
    if not fresh:
        now = datetime.now(timezone.utc).isoformat()
        places = [EVERYTHING] if has_our_hook(claude_home() / "settings.json") else hooked_folders(db)
        db.executemany("INSERT OR IGNORE INTO read_scope (path, at) VALUES (?, ?)", [(place, now) for place in places])
    db.execute("PRAGMA user_version = 8")


def copy_actions(db: sqlite3.Connection) -> None:
    """Schema 8 to 9, first step: copy every action, ids and order kept, into a table that also allows done and reopen."""
    db.execute("DROP TABLE IF EXISTS actions_new")
    db.execute("CREATE TABLE actions_new (id INTEGER PRIMARY KEY, ref TEXT NOT NULL, at TEXT NOT NULL, "
               "action TEXT NOT NULL CHECK (action IN ('forget', 'unforget', 'erase', 'done', 'reopen')))")
    db.execute("INSERT INTO actions_new (id, ref, at, action) SELECT id, ref, at, action FROM actions ORDER BY id")
    kept, had = db.execute("SELECT COUNT(*) FROM actions_new").fetchone()[0], db.execute("SELECT COUNT(*) FROM actions").fetchone()[0]
    if kept != had:
        raise sqlite3.DatabaseError(f"copied {kept} of {had} actions, so the store was left as it was")


def replace_actions(db: sqlite3.Connection) -> None:
    """Schema 8 to 9, second step: the copy takes the old table's place."""
    db.execute("DROP TABLE actions")
    db.execute("ALTER TABLE actions_new RENAME TO actions")


def upgrade_9(db: sqlite3.Connection) -> None:
    """Schema 8 to 9, inside the caller's transaction: the person's done and reopen join the actions. Every row and id stays. A store
    that already allows them (a new one, or a re-run) is only renumbered."""
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name = 'actions'").fetchone()[0]
    if "'reopen'" not in sql:
        copy_actions(db)
        replace_actions(db)
    db.execute("PRAGMA user_version = 9")


def normalize_stored(db: sqlite3.Connection) -> None:
    """Once per store, on connect: bring a schema-8 store written by an earlier build to what this one means.
    Every scope entry becomes its project's root (an old subfolder entry turned on the whole repository only in name), duplicates
    merge, the scope generation moves, and a source skipped for scope that may now be read is read again from its start.
    A saved report that rests on a message init imported is deleted with its dependencies, so it is made again without imports.
    Nothing else is touched. The marker is written in the same transaction, so a stop half way repeats it whole."""
    if meta_value(db, "normalized_3"):
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        if not meta_value(db, "normalized_3"):
            held = db.execute("SELECT path, at FROM read_scope ORDER BY at, path").fetchall()
            wanted: dict[str, str] = {}
            for path, at in held:
                wanted.setdefault(path if path == EVERYTHING else project_root(path), at)
            if {path for path, _ in held} != set(wanted):
                db.execute("DELETE FROM read_scope")
                db.executemany("INSERT INTO read_scope (path, at) VALUES (?, ?)", list(wanted.items()))
                bump_scope(db)
                scope = list(wanted)
                for (skipped,) in db.execute("SELECT path FROM scope_skips").fetchall():
                    if readable(db, Path(skipped), scope):
                        for table in ("sources", "codex_sources", "source_ranges", "test_cursors", "scope_skips"):
                            db.execute(f"DELETE FROM {table} WHERE path = ?", (skipped,))
            stale = [row[0] for row in db.execute("SELECT DISTINCT report FROM report_deps WHERE (kind = 'event' AND value LIKE 'init-%') "
                                                  "OR (kind = 'note' AND event LIKE 'init-%')")]
            for report in stale:
                db.execute("DELETE FROM report_deps WHERE report = ?", (report,))
                db.execute("DELETE FROM reports WHERE id = ?", (report,))
            set_meta(db, "normalized_3", 1)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


SKIPS = "CREATE TABLE IF NOT EXISTS scope_skips (path TEXT PRIMARY KEY)"  # sources where a line was left out for scope, to read again when it widens


def hooked_folders(db: sqlite3.Connection) -> list[str]:
    """Find the stored projects Claude Code's own settings already turn Tabstop on for. A hook sits in some folder's
    .claude/settings.local.json; it covers a stored project when that folder is the project's root, a folder inside it, or a folder
    the project's sessions ran in or above, up to but not including the home directory and the filesystem root. The narrowest
    reading of that: a hook above a repository (say /work above /work/repo) turns on only the projects with a recorded session folder
    inside it, never a project nobody ran in, and a hook in a subfolder turns on the whole repository it is in."""
    checked: dict[str, bool] = {}

    def hooked(folder: str) -> bool:
        if folder not in checked:
            checked[folder] = has_our_hook(Path(folder) / ".claude" / "settings.local.json")
        return checked[folder]

    home = os.path.realpath(Path.home())
    found: set[str] = set()
    places: dict[str, set[str]] = {}
    for row in db.execute("SELECT path FROM project_paths"):
        if hooked(row[0]):  # a project with no recorded session folder is turned on only by a hook in its own root
            found.add(project_root(row[0]))
    for cwd, root in db.execute("SELECT DISTINCT cwd, root FROM event_rows UNION SELECT DISTINCT cwd, root FROM test_runs").fetchall():
        if root and cwd:
            places.setdefault(root, set()).add(cwd)
    for root, folders in places.items():
        for start in folders:
            place = start
            while place and place not in (home, os.path.dirname(place)):
                if hooked(place):
                    found.add(project_root(root))
                    break
                place = os.path.dirname(place)
            if project_root(root) in found:
                break
    return sorted(found)


def scope_folders(db: sqlite3.Connection) -> list[str]:
    """List where Tabstop may read: the folders the user turned it on for, or the single entry for every folder. Empty means off."""
    return [row["path"] for row in db.execute("SELECT path FROM read_scope")]


def bump_scope(db: sqlite3.Connection) -> None:
    """Count a change of scope, so a batch prepared before it can tell that the answer it was prepared under has moved."""
    set_meta(db, "scope_generation", (meta_value(db, "scope_generation") or 0) + 1)


def add_scope(db: sqlite3.Connection, folder: str | None, now: datetime | None = None) -> str:
    """Turn reading on for every folder (None) or for one folder. Returns what was added. A source where lines were left out for
    scope is forgotten as read, once it may be read again, so its whole history is read from the start; what it stored stays."""
    path = project_root(folder) if folder else EVERYTHING
    db.execute("INSERT OR IGNORE INTO read_scope (path, at) VALUES (?, ?)", (path, (now or datetime.now(timezone.utc)).isoformat()))
    bump_scope(db)
    scope = scope_folders(db)
    for (skipped,) in db.execute("SELECT path FROM scope_skips").fetchall():
        if readable(db, Path(skipped), scope):
            for table in ("sources", "codex_sources", "source_ranges", "test_cursors", "scope_skips"):
                db.execute(f"DELETE FROM {table} WHERE path = ?", (skipped,))
    return path


def remove_scope(db: sqlite3.Connection, folder: str | None) -> None:
    """Turn reading off for every folder (None) or for one folder. What was stored stays, and stops showing. A project's entry goes
    with any older entry for a folder inside that same project (one an earlier build kept)."""
    if folder is None:
        db.execute("DELETE FROM read_scope WHERE path = ?", (EVERYTHING,))
    else:
        root = project_root(folder)
        for (path,) in db.execute("SELECT path FROM read_scope").fetchall():
            if path != EVERYTHING and (path == root or project_root(path) == root):
                db.execute("DELETE FROM read_scope WHERE path = ?", (path,))
    bump_scope(db)


def imports_dir() -> Path:
    """Where init keeps what the user chose to load, which is always read."""
    return default_db_path().parent / "imports"


def readable(db: sqlite3.Connection, path: Path, scope: list[str] | None = None) -> bool:
    """Say whether Tabstop may open a transcript: always what the user loaded with init, otherwise only a file in a folder Claude
    Code named after a chosen folder, or a worktree of it, or somewhere under either. This is decided from the folder's name alone,
    so a conversation outside the scope is never opened. Each line is checked again as it is stored. A subagent file follows its session."""
    path = Path(path)
    verdict = codex.readable(db, path)  # a file named like a Codex rollout is decided here, first and finally
    if verdict is not None:
        return verdict
    if is_inside(str(path), str(imports_dir())):
        return True
    scope = scope_folders(db) if scope is None else scope
    if EVERYTHING in scope:
        return True
    return bool(scope) and maybe_holds(Path(owning_session(path)[1]).parent.name, scope)


def next_seq(db: sqlite3.Connection) -> int:
    """Take the next delivery number. Called inside a write transaction, so numbers follow commit order."""
    db.execute("UPDATE meta SET value = value + 1 WHERE key = 'seq'")
    return db.execute("SELECT value FROM meta WHERE key = 'seq'").fetchone()[0]


def meta_value(db: sqlite3.Connection, key: str) -> int | None:
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(db: sqlite3.Connection, key: str, value: int) -> None:
    db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def begin(db: sqlite3.Connection, deadline: float | None = None) -> None:
    """Open a write transaction, waiting for a lock only for the time left before the deadline. A passed deadline skips the attempt."""
    if deadline is None:
        db.execute(f"PRAGMA busy_timeout = {LOCK_WAIT_MS}")
    else:
        left = deadline - time.monotonic()
        if left <= 0:
            raise OutOfTime
        db.execute(f"PRAGMA busy_timeout = {max(1, int(left * 1000))}")
    db.execute("BEGIN IMMEDIATE")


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


def mark_delivered(db: sqlite3.Connection, session: str, seq: int) -> None:
    """Move a session's delivery cursor up to seq. It never moves back."""
    db.execute("INSERT INTO delivered (session, seq) VALUES (?, ?) ON CONFLICT(session) DO UPDATE SET seq = max(seq, excluded.seq)", (session, seq))


def record_problem(db: sqlite3.Connection, session: str, kind: str, detail: str, at: str, event_ref: str = "") -> None:
    """Store a problem once, numbered for delivery."""
    db.execute("INSERT OR IGNORE INTO problems (session, event_ref, kind, detail, at, seq) VALUES (?,?,?,?,?,?)",
               (session, event_ref, kind, detail, at, stable_seq(db, f"p|{session}|{event_ref}|{kind}|{detail}")))


def share_search_text(db: sqlite3.Connection) -> None:
    """Schema 3 to 4, inside the caller's transaction: search reads text from event_rows instead of keeping a second copy."""
    db.execute("DROP TABLE events_search")
    db.execute("CREATE VIRTUAL TABLE events_search USING fts5(text, content='event_rows', content_rowid='id')")
    db.execute("INSERT INTO events_search (events_search) VALUES ('rebuild')")
    db.execute("PRAGMA user_version = 4")


def session_root(db: sqlite3.Connection, session: str) -> str:
    """Return the session's current project root as last read."""
    row = db.execute("SELECT current_root FROM sources WHERE session = ? ORDER BY read_at DESC LIMIT 1", (session,)).fetchone()
    return row["current_root"] if row else ""


def ignored_paths(db: sqlite3.Connection) -> list[str]:
    """List the folders the user has shut out of Tabstop."""
    return [row["path"] for row in db.execute("SELECT path FROM ignored")]


def ignore(db: sqlite3.Connection, folder: str, now: datetime | None = None) -> str:
    """Shut a folder out: nothing new from it is stored, and what was stored stops showing but is not deleted."""
    path = os.path.realpath(folder)
    prefix = path.rstrip("/") + "/"
    within = "({column} = ? OR substr({column}, 1, ?) = ?)"
    args = (path, len(prefix), prefix)
    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT OR IGNORE INTO ignored (path, at) VALUES (?, ?)", (path, (now or datetime.now(timezone.utc)).isoformat()))
    db.execute(f"UPDATE event_rows SET hidden = 1 WHERE {within.format(column='cwd')} OR {within.format(column='root')}", args * 2)
    db.execute(f"UPDATE work SET hidden = 1 WHERE {within.format(column='cwd')} OR project IN "
               f"(SELECT project FROM project_paths WHERE {within.format(column='path')})", args * 2)
    db.execute(f"UPDATE test_runs SET hidden = 1 WHERE {within.format(column='cwd')} OR {within.format(column='root')}", args * 2)
    db.execute(f"DELETE FROM pending_tests WHERE {within.format(column='cwd')} OR {within.format(column='root')}", args * 2)
    db.execute("COMMIT")
    return path


def note_skips(db: sqlite3.Connection, path: Path, scope: Scope) -> None:
    """Remember that lines of this source were left out for scope, so it is read again from its start when the scope widens."""
    if scope.skipped:
        db.execute("INSERT OR IGNORE INTO scope_skips (path) VALUES (?)", (str(path),))


def read_subagent(db: sqlite3.Connection, path: Path, snap: tuple[int, int] | None = None, on_batch=None) -> bool:
    """Read a subagent file's new lines for test commands and results only. Its place is kept in test_cursors, not in sources, which
    holds one row per real session. A file that shrank or changed identity is read again from its start."""
    owner, source = owning_session(path)
    stored = False
    try:
        while True:
            if not readable(db, path):
                return stored
            stat = path.stat()
            size, mtime = snap or (stat.st_size, stat.st_mtime_ns)
            row = db.execute("SELECT * FROM test_cursors WHERE path = ?", (str(path),)).fetchone()
            if row and (row["inode"], row["seen_size"], row["seen_mtime"]) == (stat.st_ino, size, mtime):
                return stored
            start = row["read_to"] if row and row["inode"] == stat.st_ino and row["read_to"] <= size else 0
            waiting = frozenset(r[0] for r in db.execute("SELECT ref FROM pending_tests"))
            generation = meta_value(db, "scope_generation")
            scan = scan_claude(path, start, "", 0, locate, "", BATCH_BYTES, None, Counts(), size, waiting, True)
            begin(db)
            try:
                scope = Scope(scope_folders(db))
                if meta_value(db, "scope_generation") != generation and not readable(db, path):
                    db.execute("ROLLBACK")
                    return stored
                testruns.keep(db, owner, source, scan, erased_event_refs(db), ignored_paths(db), scope)
                note_skips(db, path, scope)
                db.execute("INSERT OR REPLACE INTO test_cursors (path, inode, read_to, seen_size, seen_mtime) VALUES (?,?,?,?,?)",
                           (str(path), stat.st_ino, scan.settled, *((0, 0) if scan.more else (size, mtime))))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            stored = True
            if on_batch:
                on_batch(scan.settled)
            if not scan.more:
                return stored
    except (OSError, sqlite3.OperationalError):
        return stored


def erased_event_refs(db: sqlite3.Connection) -> set[str]:
    """What is erased, and the entries that carry an erased note."""
    erased = erased_refs(db)
    return erased | testruns.parent_events(db, erased)


def erased_refs(db: sqlite3.Connection) -> set[str]:
    """Return everything the user has erased, which every read must keep erased."""
    return {row["ref"] for row in db.execute("SELECT ref FROM actions WHERE action = 'erase'")}


@contextmanager
def source_file(path):
    """Open a source for reading and lend it to the helpers below, which never close it. A Codex rollout is opened once, by file
    descriptor, without following a link, and that one descriptor is used for the whole batch; a Claude transcript is opened by path."""
    if codex.is_rollout(path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if not stat_module.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(f"{path} is not a regular file")
            file = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
    else:
        file = Path(path).open("rb")
    try:
        yield file
    finally:
        file.close()


def prefix_digest(file, upto: int, digest=None, begin: int = 0, deadline: float | None = None):
    """Hash the bytes from begin to upto into a digest, continuing one already holding the bytes before begin.
    The deadline is checked between chunks. The file is borrowed: this seeks for itself and leaves it open."""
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


def samples_of(file, upto: int) -> tuple[str, str]:
    """Hash the first and the last 64 KB before upto, which costs the same however large the file is."""
    file.seek(0)
    first = file.read(min(SAMPLE_BYTES, upto))
    file.seek(max(0, upto - SAMPLE_BYTES))
    last = file.read(min(SAMPLE_BYTES, upto))
    return hashlib.sha1(first).hexdigest(), hashlib.sha1(last).hexdigest()


def sample_rewritten(row: sqlite3.Row, file, stat: os.stat_result) -> bool:
    """Tell by size, inode, the byte before the cursor and the two 64 KB samples whether the file is no longer the one we read."""
    if row["inode"] != stat.st_ino or stat.st_size < row["read_to"]:
        return True
    if row["read_to"] == 0:
        return False
    file.seek(row["read_to"] - 1)
    if file.read(1) != b"\n":
        return True
    return bool(row["sample_head"]) and samples_of(file, row["read_to"]) != (row["sample_head"], row["sample_tail"])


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


def full_digest(db: sqlite3.Connection, file, source_key: str, row: sqlite3.Row, deadline: float | None = None):
    """Hash everything read so far. None when the verified part, or any range a hook read and kept a digest of, no longer
    matches: an interior rewrite. `source_key` is the path string the source's ranges are kept under."""
    digest = prefix_digest(file, row["verified_to"], deadline=deadline)
    if digest.hexdigest() != row["head"]:
        return None
    position = row["verified_to"]
    for begin, end, want in db.execute("SELECT begin, end, digest FROM source_ranges WHERE path = ? AND begin >= ? AND end <= ? ORDER BY begin",
                                       (source_key, position, row["read_to"])).fetchall():
        if begin < position:
            continue
        if begin > position:
            digest = prefix_digest(file, begin, digest, position, deadline)
        if range_digest(file, begin, end, digest, deadline) != want:
            return None
        position = end
    return prefix_digest(file, row["read_to"], digest, position, deadline)


def store_event(db: sqlite3.Connection, session: str, event, erased: set[str], ignored: list[str], scope: Scope | None = None) -> bool:
    """Store one event and its notes once. A line already stored never changes, and a different text is reported.
    With a scope, a line that ran outside the chosen folders is left out, whatever else its file holds. True when the line is
    held in the store afterwards, False when it was left out."""
    if is_ignored(event.cwd, ignored) or is_ignored(event.root, ignored):
        return False
    if scope is not None and not scope.allows("" if event.inherited else event.cwd, event.root):
        return False
    held = db.execute("SELECT text FROM event_rows WHERE session = ? AND ref = ?", (session, event.ref)).fetchone()
    if held:
        old = without_footer(held["text"]) if event.how == "reply" else held["text"]
        if old and old != event.text:
            record_problem(db, session, "changed-text", f"{event.ref} was rewritten in its transcript, the first text stands", event.at, event.ref)
        return True
    project = project_id(event.root)
    if event.root:
        db.execute("INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (event.root, project))
    parsed, problems = parse_reply(event.text, event.ref) if event.how == "reply" else ([], [])
    wiped = event.ref in erased or any(note.ref in erased for note in parsed)
    cursor = db.execute(
        "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, byte) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (event.ref, session, project, event.root, event.cwd, event.turn, event.at, event.who, event.how,
         "" if wiped else event.text, event.byte),
    )
    if not wiped:
        db.execute("INSERT INTO events_search (rowid, text) VALUES (?, ?)", (cursor.lastrowid, event.text))
    add_notes(db, session, event.ref, project, event.at, parsed, erased)
    for problem in [] if wiped else problems:
        record_problem(db, session, problem.kind, problem.detail, event.at, event.ref)
    return True


def add_notes(db: sqlite3.Connection, session: str, event_ref: str, project: str, at: str, parsed: list, erased: set[str]) -> None:
    """Store a reply's parsed notes, each once: a note already stored for that place stays as it is."""
    for note in parsed:
        text = "" if note.ref in erased or event_ref in erased else note.text
        db.execute(
            "INSERT OR IGNORE INTO note_rows (session, event_ref, position, ref, project, named, type, text, target, at, seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (session, event_ref, note.position, note.ref, project, note.project, note.type, text, note.target, at, stable_seq(db, f"n|{session}|{event_ref}|{note.position}")),
        )


def store_work(db: sqlite3.Connection, session: str, work, ignored: list[str], scope: Scope | None = None) -> None:
    """Remember one file-changing tool call and where it ran, unless that is outside the chosen folders."""
    if is_ignored(work.cwd, ignored) or is_ignored(work.root, ignored):
        return
    if scope is not None and not scope.allows(work.cwd, work.root):
        return
    project = project_id(work.root)
    if work.root:
        db.execute("INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (work.root, project))
    db.execute("INSERT OR IGNORE INTO work (session, ref, turn, project, cwd, at, byte) VALUES (?,?,?,?,?,?,?)",
               (session, work.ref, work.turn, project, work.cwd, work.at, work.byte))


def is_subagent_file(path: Path) -> bool:
    """A subagent's transcript sits in a `subagents` folder under its session. Only its test commands are read."""
    return path.parent.name == "subagents"


def owning_session(path: Path) -> tuple[str, str]:
    """The session a file's test runs belong to and the main transcript they are credited to: a subagent file counts for the session
    that ran it, so no subagent is named."""
    if is_subagent_file(path):
        return path.parent.parent.name, str(path.parent.parent.with_suffix(".jsonl"))
    return path.stem, str(path)


BATCH_BYTES = 4_000_000
LOCK_WAIT_MS = 30_000
EMPTY = hashlib.sha1(b"").hexdigest()


@dataclass
class Prepared:
    """One batch read, hashed and parsed outside any transaction, and what the store looked like when it was prepared."""

    row: sqlite3.Row | None
    generation: int
    scan: object
    counts: Counts
    folder: str
    start: int
    inode: int
    seen: tuple[int, int]
    head: str
    verified_to: int
    unverified: int
    samples: tuple[str, str]
    rewritten: bool
    more: bool
    span: tuple | None = None
    scope_generation: int | None = None


def prepare_batch(db: sqlite3.Connection, path: Path, snap: tuple[int, int] | None, mode: str, deadline: float | None,
                  state: dict) -> Prepared | None:
    """Read one batch with no write transaction open. mode "sample" checks the file by its samples and leaves the
    read unverified; "full" hashes the whole prefix and clears the mark. None when there is nothing to read.

    Revocation guarantee: after you turn a project off, nothing new from it is stored. Admission is checked here, again immediately
    before the file is first opened and again before it is scanned, and the commit checks the scope generation once more. A read
    already in progress when the project is turned off still finishes, since there is no lock between processes, so it may look at the
    bytes once; every row it found that belongs to the turned-off project is discarded, and only rows still in scope are kept."""
    if not readable(db, path):
        return None
    stat = path.stat()
    size, mtime = snap or (stat.st_size, stat.st_mtime_ns)
    row = db.execute("SELECT * FROM sources WHERE path = ?", (str(path),)).fetchone()
    if row and (row["inode"], row["seen_size"], row["seen_mtime"]) == (stat.st_ino, size, mtime) and not (mode == "full" and row["unverified"]):
        return None
    generation, scope_generation = meta_value(db, "rebuild_generation"), meta_value(db, "scope_generation")
    start, root, here, turn = (row["read_to"], row["current_root"], row["current_cwd"], row["turn"]) if row else (0, "", "", 0)
    counts = Counts(row["n_user_texts"], row["n_origins"], row["n_conversation"], row["n_bytes"], bool(row["from_start"])) if row else Counts()
    digest, rewritten = None, False
    if not readable(db, path):  # the scope may have moved since the first check: look again right before the first open
        return None
    with source_file(path) as file:
        if row:
            rewritten = sample_rewritten(row, file, stat)
            if mode == "full" and not rewritten:
                kept = state.get("digest")
                digest = kept if kept and state.get("at") == (stat.st_ino, start) else full_digest(db, file, str(path), row, deadline)
                rewritten = digest is None
            if rewritten:
                start, root, here, turn, digest, counts = 0, "", "", 0, None, Counts()
        before = counts.copy()
        waiting = frozenset(r[0] for r in db.execute("SELECT ref FROM pending_tests"))
        if meta_value(db, "scope_generation") != scope_generation and not readable(db, path):
            return None
        scan = scan_claude(path, start, root, turn, locate, here, state.get("limit", BATCH_BYTES), deadline, counts, size, waiting)
        if scan.error:
            counts = before
        more = scan.more and not scan.error and scan.settled > start
        folder = (row["folder"] if row and start else "") or scan.folder
        span = None
        if mode == "full":
            head = prefix_digest(file, scan.settled, digest.copy() if digest else None, start if digest else 0, deadline)
            state["digest"], state["at"] = head, (stat.st_ino, scan.settled)
            head_hex, verified_to, unverified = head.hexdigest(), scan.settled, 0
        else:
            head_hex, verified_to = (row["head"], row["verified_to"]) if row and not rewritten else (EMPTY, 0)
            verified_to = min(verified_to, scan.settled)
            unverified = int(verified_to < scan.settled)
            if scan.settled > start:
                span = (start, scan.settled, prefix_digest(file, scan.settled, None, start, deadline).hexdigest())
        return Prepared(row, generation, scan, counts, folder, start, stat.st_ino, (0, 0) if more else (size, mtime), head_hex, verified_to,
                        unverified, samples_of(file, scan.settled), rewritten, more, span, scope_generation)


def commit_batch(db: sqlite3.Connection, path: Path, prepared: Prepared, now: datetime, deadline: float | None) -> bool:
    """Write a prepared batch in one short transaction. False, with nothing written, when the store moved on since it was
    prepared: the source's cursor or the rebuild generation changed. Erased and ignored refs are read here, not earlier."""
    begin(db, deadline)
    try:
        row = db.execute("SELECT read_to, inode FROM sources WHERE path = ?", (str(path),)).fetchone()
        expected = (prepared.row["read_to"], prepared.row["inode"]) if prepared.row else None
        if (tuple(row) if row else None) != expected or meta_value(db, "rebuild_generation") != prepared.generation:
            db.execute("ROLLBACK")
            return False
        if meta_value(db, "scope_generation") != prepared.scope_generation and not readable(db, path):
            db.execute("ROLLBACK")  # the scope narrowed while this batch was being read: nothing of it is stored
            return False
        session, scan = path.stem, prepared.scan
        erased, ignored, scope = erased_refs(db), ignored_paths(db), Scope(scope_folders(db))
        if prepared.rewritten:
            record_problem(db, session, "rewritten", f"{path.name} was rewritten before byte {prepared.row['read_to']}, so it is read again from the start", now.isoformat())
        for number, event in enumerate(scan.events):
            if deadline is not None and number % 256 == 255 and time.monotonic() > deadline:
                raise OutOfTime
            store_event(db, session, event, erased, ignored, scope)
        for work in scan.work:
            store_work(db, session, work, ignored, scope)
        testruns.keep(db, session, str(path), scan, erased, ignored, scope)
        note_skips(db, path, scope)
        counts = prepared.counts
        db.execute(
            "INSERT OR REPLACE INTO sources (path, tool, session, folder, project, current_root, current_cwd, turn, inode, head, read_to, "
            "seen_size, seen_mtime, read_at, error, verified_to, unverified, sample_head, sample_tail, n_user_texts, n_origins, "
            "n_conversation, n_bytes, from_start) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(path), TOOL, session, prepared.folder, project_id(scan.root), scan.root, scan.here, scan.turn, prepared.inode,
             prepared.head, scan.settled, *prepared.seen, now.isoformat(), scan.error, prepared.verified_to, prepared.unverified,
             *prepared.samples, counts.user_texts, counts.origins, counts.conversation, counts.bytes, int(bool(counts.from_start))),
        )
        if prepared.rewritten or not prepared.unverified:
            db.execute("DELETE FROM source_ranges WHERE path = ?", (str(path),))
        if prepared.span:
            db.execute("INSERT OR REPLACE INTO source_ranges (path, begin, end, digest) VALUES (?,?,?,?)", (str(path), *prepared.span))
        db.execute("COMMIT")
        return True
    except BaseException:
        db.execute("ROLLBACK")
        raise


def read_file(db: sqlite3.Connection, path: Path, now: datetime | None = None, snap: tuple[int, int] | None = None,
              mode: str = "full", on_batch=None) -> bool:
    """Bring the store up to date with one transcript, in batches that each commit, so a kill keeps the progress.
    snap is the (size, mtime) a sweep saw: reading stops there. Returns whether anything was stored."""
    if codex.is_rollout(path):
        from tabstop.store import codex_store  # a Codex rollout is read by the Codex reader, behind its own gate
        return codex_store.read_file(db, path, now, snap, mode, on_batch)
    if is_subagent_file(path):
        return read_subagent(db, path, snap, on_batch)
    stored, state = False, {}
    while True:
        done, more = read_batch(db, path, now, None, state, mode, snap)
        stored = stored or done
        if done and on_batch:
            on_batch(state.get("at", (0, 0))[1])
        if not more:
            return stored


@dataclass
class Outcome:
    """What one strict read of one file came to, per file per poll. done: the file was read to its end as of the stat this read made
    (nothing left), whether or not anything was committed; more: a batch committed and bytes remain; busy or deadline: stopped early
    with bytes remaining; error: a failure to open or stat. A caller marks a file handled only when done is true."""

    done: bool = False
    more: bool = False
    busy: bool = False
    deadline: bool = False
    error: str = ""


def is_busy(error: sqlite3.Error) -> bool:
    """Only SQLite's own busy and locked codes mean "try again later"."""
    code = getattr(error, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def read_strict(db: sqlite3.Connection, path: Path, now: datetime | None, deadline: float | None, state: dict | None, mode: str,
                snap: tuple[int, int] | None, limit: int) -> Outcome:
    """read_batch for a caller that must know what happened: the same preparing and committing, with busy and out-of-time told apart
    and every other database error raised, not stored as a failure of the file."""
    now = now or datetime.now(timezone.utc)
    state = {} if state is None else state
    try:
        for _ in range(8):
            state["limit"] = limit  # the batch size is carried in the state the preparation already takes
            prepared = prepare_batch(db, path, snap, mode, deadline, state)
            if prepared is None:
                return Outcome(done=True)
            if commit_batch(db, path, prepared, now, deadline):
                state["at"] = (prepared.inode, prepared.scan.settled)
                if prepared.scan.error:  # the parser stopped at a line it could not read: the bytes after it are not read, which is not the end of the file
                    return Outcome(error=prepared.scan.error)
                return Outcome(done=not prepared.more, more=prepared.more)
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


def read_batch(db: sqlite3.Connection, path: Path, now: datetime | None = None, deadline: float | None = None,
               state: dict | None = None, mode: str = "full", snap: tuple[int, int] | None = None, strict: bool = False,
               limit: int = BATCH_BYTES) -> tuple[bool, bool] | Outcome:
    """Read and store one batch of whole lines, all or nothing. Returns whether it stored and whether lines remain.
    Hashing and parsing happen before the write transaction; a batch the store moved past is dropped and prepared again.
    A half-read file records no seen size, so it still counts as unread. Failures are stored, never raised.
    With strict=True it returns an Outcome instead and raises every error that is not busy (see read_strict)."""
    if strict:
        return read_strict(db, path, now, deadline, state, mode, snap, limit)
    now = now or datetime.now(timezone.utc)
    state = {} if state is None else state
    stat = None
    try:
        for _ in range(8):
            prepared = prepare_batch(db, path, snap, mode, deadline, state)
            stat = stat or path.stat()
            if prepared is None:
                return False, False
            if commit_batch(db, path, prepared, now, deadline):
                state["at"] = (prepared.inode, prepared.scan.settled)
                return True, prepared.more
            state.clear()
        return False, False
    except OSError:
        return False, False
    except sqlite3.OperationalError as error:
        if "locked" not in str(error) and "busy" not in str(error):
            record_failure(db, path, stat.st_ino if stat else 0, str(error), now)
        return False, False
    except OutOfTime:
        return False, False
    except Exception as error:
        record_failure(db, path, stat.st_ino if stat else 0, str(error), now)
        return False, False


def record_failure(db: sqlite3.Connection, path: Path, inode: int, error: str, now: datetime) -> None:
    """Remember why a file could not be stored, so it shows. If even this fails, the next read tries again."""
    try:
        db.execute("UPDATE sources SET error = ?, read_at = ? WHERE path = ?",
                   (f"could not store: {error}", now.isoformat(), str(path)))
        if not db.execute("SELECT 1 FROM sources WHERE path = ?", (str(path),)).fetchone():
            db.execute(
                "INSERT INTO sources (path, tool, session, folder, project, current_root, current_cwd, turn, inode, head, read_to, seen_size, "
                "seen_mtime, read_at, error) VALUES (?,?,?,?,?,?,?,0,?,?,0,0,0,?,?)",
                (str(path), TOOL, path.stem, "", "", "", "", inode, EMPTY, now.isoformat(),
                 f"could not store: {error}"),
            )
    except (OSError, sqlite3.Error):
        pass


def transcript_paths(root: Path) -> list[Path]:
    """List main session files. Subagents live deeper, so they are never picked up."""
    return sorted(root.glob("*/*.jsonl"))


def read_all(db: sqlite3.Connection, root: Path, now: datetime | None = None, subagents: bool = False) -> None:
    """Catch up on every main transcript the user turned Tabstop on for. A file that has gone keeps what was already read from it. Subagent files are read
    only when asked (a rebuild), for their test commands: the background reader does it otherwise."""
    
    scope = scope_folders(db)
    for path in [*transcript_paths(root), *(catchup.walk_subagents(root) if subagents else [])]:
        if readable(db, path, scope):
            read_file(db, path, now)


def rebuild(db: sqlite3.Connection, root: Path, force: bool = False) -> None:
    """Throw away everything derived and read again. The user's actions are kept and re-applied.

    The result equals what incremental reads built only when transcripts only ever grew, the folders attribution
    read are as they were, and no ignore was added after the rows were read. Otherwise reads keep history a rebuild cannot.
    """
    missing = [row["path"] for row in db.execute("SELECT path FROM sources UNION SELECT path FROM test_cursors")
               if ((codex.home_of(db, row["path"]) is None or not Path(row["path"]).exists()) if codex.is_rollout(row["path"]) else not Path(row["path"]).exists())]  # a Codex file is looked at only inside a consented home
    if missing and not force:
        raise MissingTranscripts(f"{len(missing)} transcripts are gone, a rebuild would lose them")
    from tabstop.ingest import reader  # a rebuild holds the reader lock, so a mark left by a killed one can be told from a live one
    lock = reader.try_lock(db)
    if lock is None:
        raise RebuildBusy("a reader or another rebuild is running, so nothing was changed")
    try:
        db.execute("BEGIN IMMEDIATE")
        set_meta(db, "rebuilding", 1)
        db.execute("UPDATE meta SET value = value + 1 WHERE key = 'rebuild_generation'")
        # Items keep the number they had, so no session cursor has to move and nothing undelivered is acknowledged.
        db.execute("INSERT OR IGNORE INTO seq_keep SELECT 'n|' || session || '|' || event_ref || '|' || position, seq FROM note_rows")
        db.execute("INSERT OR IGNORE INTO seq_keep SELECT 'p|' || session || '|' || event_ref || '|' || kind || '|' || detail, seq FROM problems")
        for table in DERIVED_TABLES:
            db.execute(f"DELETE FROM {table}")
        db.execute("INSERT INTO events_search (events_search) VALUES ('delete-all')")
        db.execute("COMMIT")
        read_all(db, root, subagents=True)
        from tabstop.store import codex_store
        codex_store.read_all(db)
        db.execute("DELETE FROM seq_keep")
        set_meta(db, "rebuilding", 0)  # still holding the lock, so no other rebuild's mark is cleared. A failed rebuild keeps its mark for the reader to recover
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")
        os.close(lock)


@dataclass
class ActionState:
    """What the person's actions made of one ID. Visibility (forget, unforget) and completion (done, reopen) are independent, and an
    erase is final: later rows change nothing. `events` lists every action in the order it was recorded, as (id, at, action)."""

    erased: bool = False
    visible: bool = True
    person_done: bool = False
    events: list = field(default_factory=list)


def action_states(db: sqlite3.Connection) -> dict[str, ActionState]:
    """Reduce the actions to each ID's state. This is the one place that reads them; every reader asks it."""
    states: dict[str, ActionState] = {}
    for row in db.execute("SELECT id, ref, at, action FROM actions ORDER BY id"):
        state = states.setdefault(row["ref"], ActionState())
        if state.erased:
            continue
        state.events.append((row["id"], row["at"], row["action"]))
        if row["action"] == "erase":
            state.erased = True
        elif row["action"] in ("forget", "unforget"):
            state.visible = row["action"] == "unforget"
        else:
            state.person_done = row["action"] == "done"
    return states


def note_identity(row: sqlite3.Row) -> tuple:
    """Say what makes two copies of a note the same record. Erased text is blank in every copy, so it cannot differ."""
    return row["event_ref"], row["position"], row["type"], row["target"], row["project"], row["named"], row["text"]


def note_hash(row: sqlite3.Row) -> str:
    return hashlib.sha1(repr(note_identity(row)).encode()).hexdigest()


def event_hash(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


def drop_reports(db: sqlite3.Connection, refs: set[str]) -> None:
    """Delete every saved report that read any turn holding these refs, known from live rows or from what reports saved."""
    turns = set()
    for ref in refs:
        turns |= {(row["session"], row["turn"]) for row in db.execute(
            "SELECT session, turn FROM event_rows WHERE ref = ? UNION "
            "SELECT session, turn FROM report_deps WHERE kind != 'folder' AND (value = ? OR event = ?)", (ref, ref, ref))}
    reports = {row["report"] for session, turn in turns for row in db.execute(
        "SELECT report FROM report_deps WHERE session = ? AND turn = ?", (session, turn))}
    for report in reports:
        db.execute("DELETE FROM report_deps WHERE report = ?", (report,))
        db.execute("DELETE FROM reports WHERE id = ?", (report,))


def has_project(db: sqlite3.Connection, project: str) -> bool:
    """Say whether anything at all was ever read for this project."""
    return bool(db.execute("SELECT 1 FROM events WHERE project = ? LIMIT 1", (project,)).fetchone())


def init_done(db: sqlite3.Connection, project: str) -> bool:
    """Say whether a project's history was already loaded."""
    return bool(db.execute("SELECT 1 FROM events WHERE project = ? AND ref LIKE 'init-%' LIMIT 1", (project,)).fetchone())


def last_typed(db: sqlite3.Connection, project: str) -> str:
    """Return the user's newest words in a project, which need no note and no model to be true."""
    row = db.execute("SELECT text FROM events WHERE project = ? AND who = 'you' AND how != 'script' AND text != '' ORDER BY at DESC, byte DESC LIMIT 1",
                     (project,)).fetchone()
    return row["text"] if row else ""


MIN_PREFIX = 6
SHORT_REF = 8


def short_ref(ref: str) -> str:
    """A message ID as shown to a person: its first 8 characters. Note IDs are already short and stay whole."""
    return ref[:SHORT_REF] if len(ref) > 12 else ref


def eligible_ref(db: sqlite3.Connection, ref: str, scope: list[str] | None = None) -> bool:
    """Say whether an ID names a record an ordinary command may touch: one whose text is still stored (not erased), that ran in a chosen
    project, and that is not in an ignored folder. A note counts by the entry it was written in."""
    scope = scope_folders(db) if scope is None else scope
    ignored = ignored_paths(db)
    places = db.execute("SELECT cwd, root FROM event_rows WHERE ref = ? AND text != ''", (ref,)).fetchall()
    if ref not in erased_refs(db):  # a note may have no text of its own (done:), so it is judged by the entry it was written in
        places += db.execute("SELECT e.cwd, e.root FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
                             "WHERE n.ref = ? AND e.text != ''", (ref,)).fetchall()
    return any(Scope(scope).allows(place["cwd"]) and not is_ignored(place["cwd"], ignored) and not is_ignored(place["root"], ignored) for place in places)


def resolve_ref(db: sqlite3.Connection, ref: str) -> str:
    """Turn a unique prefix (at least 6 characters) of a stored ID into the whole ID. Only records an ordinary command may touch take
    part (in a chosen project, not erased), so a prefix never reaches, and an ambiguity never lists, anything out of scope. An ID that
    is held whole, or that no eligible ID starts with, comes back as it was, so the callers' own refusals still apply."""
    if len(ref) < MIN_PREFIX or any(db.execute(f"SELECT 1 FROM {table} WHERE ref = ? LIMIT 1", (ref,)).fetchone() for table in ("event_rows", "note_rows")):
        return ref
    scope = scope_folders(db)
    found = sorted(one for one in {row[0] for table in ("event_rows", "note_rows")
                                   for row in db.execute(f"SELECT DISTINCT ref FROM {table} WHERE ref >= ? AND ref < ?", (ref, ref + "\U0010ffff"))}
                   if eligible_ref(db, one, scope))
    if len(found) <= 1:
        return found[0] if found else ref
    length = SHORT_REF
    while length < max(map(len, found)) and len({one[:length] for one in found}) < len(found):
        length += 1
    shown = ", ".join(one[:length] for one in found[:6]) + (f" and {len(found) - 6} more" if len(found) > 6 else "")
    error = UnknownRef(f"{ref} starts {len(found)} IDs: {shown}")
    error.next_step = "Nothing was changed. Give more characters of the one you mean"
    raise error


def check_ref(db: sqlite3.Connection, ref: str, action: str) -> None:
    """Refuse an action before anything changes, when its ID is unknown, erased, or shared by different records."""
    copies = db.execute("SELECT * FROM note_rows WHERE ref = ?", (ref,)).fetchall()
    note = bool(copies)
    message = db.execute("SELECT 1 FROM event_rows WHERE ref = ?", (ref,)).fetchone()
    parents = {row["event_ref"] for row in copies} | ({ref} if message else set())
    shared = len({note_identity(row) for row in copies}) > 1 or any(
        db.execute("SELECT COUNT(DISTINCT text) FROM event_rows WHERE ref = ? AND text != ''", (parent,)).fetchone()[0] > 1
        for parent in (parents if action == "erase" else ({ref} if message and not note else set())))
    saved = db.execute("SELECT kind, identity, event FROM report_deps WHERE value = ? AND kind != 'folder'", (ref,)).fetchall()
    if saved:
        live = {note_hash(row) for row in copies}
        if message and not note:
            live |= {event_hash(row["text"]) for row in db.execute("SELECT DISTINCT text FROM event_rows WHERE ref = ? AND text != ''", (ref,))}
        shared = shared or len(live | {row["identity"] for row in saved}) > 1
    if action == "erase":
        for parent in parents | {row["event"] for row in saved if row["event"]}:
            held = {row["identity"] for row in db.execute("SELECT identity FROM report_deps WHERE kind = 'event' AND value = ?", (parent,))}
            held |= {event_hash(row["text"]) for row in db.execute("SELECT DISTINCT text FROM event_rows WHERE ref = ? AND text != ''", (parent,))}
            shared = shared or len(held - {event_hash("")}) > 1
    if shared:
        error = UnknownRef(f"{ref} belongs to two different records, so it names neither")
        error.next_step = "Nothing was changed. Use the other note's ID, or leave this one"
        raise error
    if not note and not message and not saved:
        raise UnknownRef(f"no note or message has the id {ref}")
    if not note and action != "erase" and not any(row["kind"] == "note" for row in saved):
        error = UnknownRef(f"{short_ref(ref)} is a message, and only erase can act on a message")
        error.next_step = f"To remove its text for good, run: tabstop erase {short_ref(ref)}"
        raise error
    if (action_states(db).get(ref) or ActionState()).erased:
        error = UnknownRef(f"{short_ref(ref)} is erased, and an erase cannot be undone")
        error.next_step = "Nothing more is needed for this ID"
        raise error


def record_action(db: sqlite3.Connection, ref: str, action: str, now: datetime | None = None) -> bool:
    """Record a user's forget, unforget, erase, done or reopen. Only known items can be acted on, and an erase stays. An action that
    would change nothing (forgetting what is forgotten, reopening what the person did not close) writes no row and returns False."""
    check_ref(db, ref, action)
    state = action_states(db).get(ref) or ActionState()
    if action != "erase" and (state.visible == (action == "unforget") if action in ("forget", "unforget") else state.person_done == (action == "done")):
        return False
    moment = (now or datetime.now(timezone.utc)).isoformat()
    db.execute("INSERT INTO actions (ref, action, at) VALUES (?,?,?)", (ref, action, moment))
    return True


def forget(db: sqlite3.Connection, ref: str, now: datetime | None = None) -> bool:
    """Hide a note from status, undoing whatever it did, while keeping its data."""
    return record_action(db, ref, "forget", now)


def unforget(db: sqlite3.Connection, ref: str, now: datetime | None = None) -> bool:
    """Bring a forgotten note back, along with whatever it did."""
    return record_action(db, ref, "unforget", now)


def erase(db: sqlite3.Connection, ref: str, now: datetime | None = None) -> None:
    """Remove a note's text and its source message from this store's files for good, keeping only the ID."""
    db.execute("BEGIN IMMEDIATE")
    try:
        from tabstop.store import codex_store
        if codex_store.erase(db, ref):  # a Codex message is remembered by a fingerprint, not by its ID
            db.execute("COMMIT")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return
        record_action(db, ref, "erase", now)
        sources = db.execute("SELECT DISTINCT event_ref FROM note_rows WHERE ref = ?", (ref,)).fetchall()
        drop_reports(db, {row["event_ref"] for row in sources} | {ref})
        for event_ref in {row["event_ref"] for row in sources} | {ref}:
            db.execute("INSERT INTO events_search (events_search, rowid, text) SELECT 'delete', id, text FROM event_rows "
                       "WHERE ref = ? AND text != ''", (event_ref,))
            db.execute("UPDATE event_rows SET text = '' WHERE ref = ?", (event_ref,))
            db.execute("DELETE FROM problems WHERE event_ref = ?", (event_ref,))
        db.execute("UPDATE note_rows SET text = '' WHERE ref = ? OR event_ref = ?", (ref, ref))
        for event_ref in {row["event_ref"] for row in sources} | {ref}:
            db.execute("DELETE FROM test_runs WHERE event_ref = ?", (event_ref,))
            db.execute("DELETE FROM pending_tests WHERE event_ref = ?", (event_ref,))
        db.execute("INSERT INTO events_search (events_search) VALUES ('optimize')")
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def script_sessions(db: sqlite3.Connection) -> set[str]:
    """The sessions a script ran, not a person: no message typed or picked, and at least one script prompt (claude -p, the SDK).
    Search and the overview both ask this one question."""
    rows = db.execute("SELECT session FROM events GROUP BY session "
                      "HAVING SUM(who = 'you' AND how != 'script') = 0 AND SUM(how = 'script') > 0")
    return {row["session"] for row in rows}


def script_projects(db: sqlite3.Connection) -> set[str]:
    """The projects whose every session was a script session, which no person worked in."""
    skip = script_sessions(db)
    if not skip:
        return set()
    sessions: dict[str, set[str]] = {}
    for row in db.execute("SELECT DISTINCT project, session FROM events WHERE project != ''"):
        sessions.setdefault(row["project"], set()).add(row["session"])
    return {project for project, held in sessions.items() if held <= skip}


def search_terms(words: str) -> list[str]:
    """The words a search looks for, as the index sees them."""
    return re.findall(r"\w+", words)


def search(db: sqlite3.Connection, words: str, project: str | None = None, scripts: bool = False) -> list[sqlite3.Row]:
    """Find messages that hold every word, newest first, each one once even when a forked session holds a copy. A project narrows it;
    messages of script sessions stay out unless asked for."""
    terms = search_terms(words)
    if not terms:
        return []
    query = " ".join(f'"{term}"' for term in terms)
    skip = set() if scripts else script_sessions(db)
    rows = db.execute(
        "SELECT e.ref, e.session, e.project, e.cwd, e.at, e.who, e.how, e.text, e.turn "
        "FROM events_search s JOIN events e ON e.id = s.rowid WHERE events_search MATCH ?"
        + (" AND e.project = ?" if project else "") + " ORDER BY e.at DESC, e.ref, e.session",
        (query, project) if project else (query,),
    ).fetchall()
    found, seen = [], set()
    scope = scope_folders(db)
    for row in rows:
        if row["session"] in skip or row["ref"] in seen or not event_in_scope(row["cwd"], scope):  # a copy out of scope never hides one in it
            continue
        seen.add(row["ref"])
        found.append(row)
    return found


STOP_WORDS = frozenset((
    "a an and any are as at be been but by can could did do does for from had has have here how i if in into is it its may me might my of on or "
    "our shall should so some than that the their then there these this those to us was we were what when where which who whom why will with "
    "would you your about also just please").split())
PREFIX_FROM = 4  # a word this long or longer also matches the words that begin with it, in the word-match fallback and in notes


def query_plan(words: str) -> tuple[list[str], list[str], list[str]]:
    """Split a question into what is searched for: the words as typed without the fixed stop words (all of them stay, there is no
    cap), the lowercased words, and the stop words dropped. A question made only of stop words is searched as typed."""
    terms = search_terms(words)
    kept = [term for term in terms if term.lower() not in STOP_WORDS]
    if not kept:
        return terms, [term.lower() for term in terms], []
    return kept, [term.lower() for term in kept], [term.lower() for term in terms if term.lower() in STOP_WORDS]


_INDEX = None
SCRATCH = "scratch"  # tables of a private in-memory index, not of the store


def note_tokens(text: str) -> list[str]:
    """The words of a text exactly as the search index makes them, in order: the text goes through an in-memory FTS5 table with the same
    tokenizer as the real index (unicode61) and its words are read back from fts5vocab. Nothing about the tokenizer is restated here."""
    return list(index_words(text))


@lru_cache(maxsize=4096)
def index_words(text: str) -> tuple:
    global _INDEX
    if _INDEX is None:
        _INDEX = sqlite3.connect(":memory:")
        for sql in ("CREATE VIRTUAL TABLE {} USING fts5(x)", "CREATE VIRTUAL TABLE {} USING fts5vocab(" + SCRATCH + ", 'instance')"):
            _INDEX.execute(sql.format(SCRATCH if "fts5(x)" in sql else SCRATCH + "_words"))
    _INDEX.execute(f"DELETE FROM {SCRATCH}")
    _INDEX.execute(f"INSERT INTO {SCRATCH} (x) VALUES (?)", (text,))
    return tuple(row[0] for row in _INDEX.execute(f"SELECT term FROM {SCRATCH}_words ORDER BY offset"))


def prefix_term(term: str) -> bool:
    """Whether a typed word also matches longer words that begin with it."""
    return len(term) >= PREFIX_FROM


def term_label(term: str) -> str:
    """A word as the fallback labels it: with a star when it matches by prefix."""
    return term.lower() + ("*" if prefix_term(term) else "")


def term_hit(tokens: list[str], term: str, prefix: bool = True) -> bool:
    """Whether a text's words hold a typed word: a word of the index equal to it, or beginning with it when it is long enough. A typed
    word the index splits (foo_bar) needs its parts next to each other, as the phrase the index searches for."""
    parts = note_tokens(term)
    if not parts:
        return False
    last = len(parts) - 1
    for start in range(len(tokens) - last):
        if tokens[start:start + last] == parts[:last] and (tokens[start + last] == parts[last] or
                                                          (prefix and prefix_term(term) and tokens[start + last].startswith(parts[last]))):
            return True
    return False


def search_partial(db: sqlite3.Connection, terms: list[str], project: str | None = None, scripts: bool = False) -> list[tuple[sqlite3.Row, list[str]]]:
    """The word-match fallback: messages that hold some of the words, each with the words it held. Used only when no message holds
    them all. Every distinct word is matched literally, and by prefix when it is long enough. Best first: the most words, then the
    index's own score, then newest, then ID. A message appears once, and the same filters as `search` apply."""
    distinct = list(dict.fromkeys(term.lower() for term in terms))
    if not distinct:
        return []
    query = " OR ".join(f'"{term}"' + ("*" if prefix_term(term) else "") for term in distinct)
    skip = set() if scripts else script_sessions(db)
    rows = db.execute(
        "SELECT e.ref, e.session, e.project, e.cwd, e.at, e.who, e.how, e.text, e.turn, bm25(events_search) AS rank "
        "FROM events_search s JOIN events e ON e.id = s.rowid WHERE events_search MATCH ?" + (" AND e.project = ?" if project else ""),
        (query, project) if project else (query,)).fetchall()
    scope = scope_folders(db)
    found = []
    for row in rows:
        if row["session"] in skip or not event_in_scope(row["cwd"], scope):
            continue
        tokens = note_tokens(row["text"])
        held = [term for term in distinct if term_hit(tokens, term)]
        if held:
            found.append((row, held))
    found.sort(key=lambda item: (item[0]["session"]))
    found.sort(key=lambda item: item[0]["ref"])
    found.sort(key=lambda item: item[0]["at"], reverse=True)
    found.sort(key=lambda item: (-len(item[1]), item[0]["rank"]))
    seen, unique = set(), []
    for row, held in found:
        if row["ref"] not in seen:
            seen.add(row["ref"])
            unique.append((row, held))
    return unique


def turn_rows(db: sqlite3.Connection, ref: str) -> tuple[sqlite3.Row | None, list[sqlite3.Row]]:
    """A message and every typed, script or reply message of its turn in the same session, in the order they came.
    A note's ID names the message it was written in. Hidden and erased messages are not there."""
    row = db.execute("SELECT * FROM events WHERE ref = ? AND text != '' ORDER BY session LIMIT 1", (ref,)).fetchone()
    if row is None:
        row = db.execute("SELECT e.* FROM notes n JOIN events e ON e.session = n.session AND e.ref = n.event_ref "
                         "WHERE n.ref = ? AND e.text != '' ORDER BY e.session LIMIT 1", (ref,)).fetchone()
    if row is None:
        return None, []
    return row, db.execute("SELECT * FROM events WHERE session = ? AND turn = ? AND how IN ('typed', 'script', 'reply') AND text != '' "
                           "ORDER BY byte, id", (row["session"], row["turn"])).fetchall()


def deliver(db: sqlite3.Connection, session: str, seq: int, generation: int) -> bool:
    """one conditional write that records a delivery only while the rebuild generation is unchanged)."""
    raise NotImplementedError("deliver")

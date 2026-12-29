"""Schema upgrades, one function per version step."""

import contextlib
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tabstop.core import safewalk
from tabstop.core.projects import (
    EVERYTHING,
    claude_home,
    has_our_hook,
    project_root,
)

from . import actions, importfiles, transactions
from .errors import SchemaMismatch
from .meta import AWAY, PARKED, PARKED_MARK, REPAIRS, meta_value, refile_key, set_meta
from .schema import (
    AGENT_INDEXES,
    AGENT_TABLES,
    ATTRIBUTION_SCHEMA,
    CODEX_TABLES,
    EVENT_INDEXES,
    FIELD_TABLES,
    FIELDS,
    GATE_TABLES,
    INDEXES_10,
    INDEXES_11,
    INSTALL_TABLES,
    LATEST_RUN_INDEXES,
    NEW_COLUMNS_10,
    NEW_COLUMNS_11,
    NEW_COLUMNS_12,
    NEW_COLUMNS_13,
    NEW_COLUMNS_14,
    PEER_TABLES,
    REPAIR_INDEXES,
    REPORT_SCHEMA,
    SCHEMA_2,
    SKIPS,
    SOURCE_COLUMNS,
    TODO_TABLES,
    TRIGGERS_10,
)
from .scope import bump_scope, hooked_folders, readable


def upgrade(db: sqlite3.Connection) -> None:
    """Schema 2 to 3, inside the caller's transaction: saved reports, and the fields teams will
    need. Every row stays.
    """
    for statement in REPORT_SCHEMA.split(";"):
        db.execute(statement)
    for table in FIELD_TABLES:
        for field in FIELDS:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {field}")


def upgrade_5(db: sqlite3.Connection) -> None:
    """Schema 4 to 5, inside the caller's transaction: the reader's marks and counters, one delivery
    counter and the delivery cursors. Every row stays, and every old head was a full-prefix hash, so
    old rows start verified.
    """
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
    db.execute(
        "CREATE TABLE source_ranges (path TEXT NOT NULL, begin INTEGER NOT NULL, end INTEGER NOT "
        "NULL, digest TEXT NOT NULL, PRIMARY KEY (path, begin))"
    )
    db.execute("CREATE TABLE seq_keep (key TEXT PRIMARY KEY, seq INTEGER NOT NULL)")
    db.execute("PRAGMA user_version = 5")


def upgrade_6(db: sqlite3.Connection) -> None:
    """Schema 5 to 6, inside the caller's transaction: a row may be a script's prompt (how =
    'script'). Only the CHECK is relaxed, so no row changes and the table is not rebuilt.
    """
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
    """Schema 6 to 7, inside the caller's transaction: test runs, and the calls waiting for their
    results. Every row stays. A store with nothing read yet has no history to repair, so it starts
    with the repair done.
    """
    db.execute(
        "CREATE TABLE IF NOT EXISTS test_runs (id INTEGER PRIMARY KEY, project TEXT NOT NULL, "
        "session TEXT NOT NULL, ref TEXT NOT NULL UNIQUE, "
        "event_ref TEXT NOT NULL, at TEXT NOT NULL, command TEXT NOT NULL, "
        "result TEXT NOT NULL CHECK (result IN ('passed', 'failed', 'output says passed', 'output "
        "says failed', 'unclear')), "
        "source TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL DEFAULT '', "
        "root TEXT NOT NULL DEFAULT '')"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS test_cursors (path TEXT PRIMARY KEY, inode INTEGER NOT NULL, "
        "read_to INTEGER NOT NULL, seen_size INTEGER NOT NULL, seen_mtime INTEGER NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS pending_tests (ref TEXT PRIMARY KEY, session TEXT NOT NULL, "
        "event_ref TEXT NOT NULL, at TEXT NOT NULL, command TEXT NOT NULL, "
        "runner TEXT NOT NULL, alone INTEGER NOT NULL, marker INTEGER NOT NULL, cwd TEXT NOT NULL, "
        "root TEXT NOT NULL, source TEXT NOT NULL)"
    )
    if not any(db.execute("SELECT 1 FROM sources LIMIT 1")):
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('repair_7', 1)")
    db.execute("PRAGMA user_version = 7")


def upgrade_8(db: sqlite3.Connection, fresh: bool = False) -> None:
    """Schema 7 to 8, inside the caller's transaction: the folders Tabstop may read. A new store
    reads nothing until the user installs.
    """
    db.execute("CREATE TABLE IF NOT EXISTS read_scope (path TEXT PRIMARY KEY, at TEXT NOT NULL)")
    db.execute(SKIPS)
    if not fresh:
        now = datetime.now(timezone.utc).isoformat()
        places = (
            [EVERYTHING] if has_our_hook(claude_home() / "settings.json") else hooked_folders(db)
        )
        db.executemany(
            "INSERT OR IGNORE INTO read_scope (path, at) VALUES (?, ?)",
            [(place, now) for place in places],
        )
    db.execute("PRAGMA user_version = 8")


def copy_actions(db: sqlite3.Connection) -> None:
    """Schema 8 to 9, first step: copy every action, ids and order kept, into a table that also
    allows done and reopen.
    """
    db.execute("DROP TABLE IF EXISTS actions_new")
    db.execute(
        "CREATE TABLE actions_new (id INTEGER PRIMARY KEY, ref TEXT NOT NULL, at TEXT NOT NULL, "
        "action TEXT NOT NULL CHECK (action IN ('forget', 'unforget', 'erase', 'done', 'reopen')))"
    )
    db.execute(
        "INSERT INTO actions_new (id, ref, at, action) SELECT id, ref, at, action FROM actions "
        "ORDER BY id"
    )
    kept, had = (
        db.execute("SELECT COUNT(*) FROM actions_new").fetchone()[0],
        db.execute("SELECT COUNT(*) FROM actions").fetchone()[0],
    )
    if kept != had:
        raise sqlite3.DatabaseError(
            f"copied {kept} of {had} actions, so the store was left as it was"
        )


def replace_actions(db: sqlite3.Connection) -> None:
    """Schema 8 to 9, second step: the copy takes the old table's place."""
    db.execute("DROP TABLE actions")
    db.execute("ALTER TABLE actions_new RENAME TO actions")


def upgrade_9(db: sqlite3.Connection) -> None:
    """Schema 8 to 9, inside the caller's transaction: the person's done and reopen join the
    actions. Every row and id stays. A store that already allows them (a new one, or a re-run) is
    only renumbered.
    """
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name = 'actions'").fetchone()[0]
    if "'reopen'" not in sql:
        copy_actions(db)
        replace_actions(db)
    db.execute("PRAGMA user_version = 9")


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def time_key(at: str | None) -> int | None:
    """The one normalized time key: UTC epoch microseconds of a transcript timestamp, read by the
    product's own `parse_time`. None for a value that is no time, which then never matches a time
    filter.
    """
    from tabstop.core.viewtypes import parse_time

    try:
        parsed = parse_time(at or "")
        return None if parsed is None else (parsed - EPOCH) // timedelta(microseconds=1)
    except (ValueError, OverflowError, TypeError):
        return None


def upgrade_10(db: sqlite3.Connection) -> None:
    """Schema 9 to 10, inside the caller's transaction: the folders inventory, insert sequences, the
    normalized time key, problem provenance, the dependency indexes, and the triggers that keep
    them. Every row and every existing sequence stays; new columns start 0.
    """
    if db.execute("PRAGMA user_version").fetchone()[0] >= 10:
        return
    for table, column, kind in NEW_COLUMNS_10:
        if not any(row["name"] == column for row in db.execute(f"PRAGMA table_info({table})")):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    for name, ddl in (
        ("folders", "CREATE TABLE folders (cwd TEXT PRIMARY KEY)"),
        (
            "problem_folders",
            "CREATE TABLE problem_folders (problem INTEGER, cwd TEXT, PRIMARY KEY (problem, cwd))",
        ),
    ):
        if (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
            ).fetchone()
            is None
        ):  # a name already taken by anything else still fails the step
            db.execute(ddl)
    db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('ignore_generation', 0)")
    db.execute(
        "INSERT OR IGNORE INTO folders SELECT cwd FROM event_rows UNION SELECT cwd FROM work UNION "
        "SELECT cwd FROM test_runs "
        "UNION SELECT current_cwd FROM sources UNION SELECT folder FROM sources"
    )
    db.executemany(
        "UPDATE event_rows SET at_key = ? WHERE id = ?",
        [
            (time_key(row["at"]), row["id"])
            for row in db.execute("SELECT id, at FROM event_rows").fetchall()
        ],
    )
    db.execute("UPDATE sources SET first_state = 2 WHERE read_to = 0")
    # a saved report's dependency counts by the folder recorded with it. Legacy rows have none, so
    # take it from the dependency's own event row while that still exists; it stays empty only where
    # the source is truly gone.
    db.execute(
        "UPDATE report_deps SET cwd = COALESCE((SELECT e.cwd FROM event_rows e WHERE e.session = "
        "report_deps.session AND "
        "e.ref = CASE report_deps.kind WHEN 'note' THEN report_deps.event ELSE report_deps.value "
        "END LIMIT 1), '') WHERE kind != 'folder' AND cwd = ''"
    )
    for statement in INDEXES_10:
        db.execute(statement)
    for statement in TRIGGERS_10:
        db.execute(statement)
    db.execute("PRAGMA user_version = 10")


def normalize_stored(db: sqlite3.Connection) -> None:
    """Once per store, on connect: bring a schema-8 store written by an earlier build to what this
    one means.
    """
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
                db.executemany(
                    "INSERT INTO read_scope (path, at) VALUES (?, ?)", list(wanted.items())
                )
                bump_scope(db)
                scope = list(wanted)
                for (skipped,) in db.execute("SELECT path FROM scope_skips").fetchall():
                    if readable(db, Path(skipped), scope):
                        for table in (
                            "sources",
                            "codex_sources",
                            "source_ranges",
                            "test_cursors",
                            "scope_skips",
                        ):
                            db.execute(f"DELETE FROM {table} WHERE path = ?", (skipped,))
            stale = [
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT report FROM report_deps WHERE (kind = 'event' AND value LIKE "
                    "'init-%') "
                    "OR (kind = 'note' AND event LIKE 'init-%')"
                )
            ]
            for report in stale:
                db.execute("DELETE FROM report_deps WHERE report = ?", (report,))
                db.execute("DELETE FROM reports WHERE id = ?", (report,))
            set_meta(db, "normalized_3", 1)
        db.execute("COMMIT")
    except BaseException:
        transactions.rollback(db)
        raise


ERASED_FIELDS = "erased_fields_1"
ERASED_NAMES = (
    "erased_names_1"  # its own mark, since a build never released also set erased_fields_1
)


def clear_old_erased(db: sqlite3.Connection) -> None:
    """Once per store, on connect: an erase by an earlier build blanked a note's text but kept its
    target and project name, so clear them for every erased note and every note of its message,
    then take the name out of the erased lines kept in imported files."""
    if meta_value(db, ERASED_FIELDS) and meta_value(db, ERASED_NAMES):
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        gone = "SELECT ref FROM actions WHERE action = 'erase'"
        if not meta_value(db, ERASED_FIELDS):
            db.execute(
                "UPDATE note_rows SET target = '', named = '' WHERE ref IN (" + gone + ") "
                "OR event_ref IN (" + gone + ") OR event_ref IN (SELECT event_ref FROM note_rows "
                "WHERE ref IN (" + gone + "))"
            )
            set_meta(db, ERASED_FIELDS, 1)
        # a folder or file that could not be handled leaves the mark unset and stamps the failure,
        # so an open within ten minutes leaves the files alone and a later one tries again, and the
        # store opens either way
        if not meta_value(db, ERASED_NAMES) and not actions.backed_off(db, actions.NAMES_FAILED_AT):
            if importfiles.unname_erased({row[0] for row in db.execute(gone)}):
                set_meta(db, ERASED_NAMES, 1)
            else:
                set_meta(db, actions.NAMES_FAILED_AT, int(time.time()))
        db.execute("COMMIT")
    except BaseException:
        transactions.rollback(db)
        raise


def migrate(db: sqlite3.Connection) -> int:
    """Bring an older store up to this schema in one transaction; return its final version."""
    db.execute("BEGIN IMMEDIATE")
    try:
        version, moved = run_steps(db, db.execute("PRAGMA user_version").fetchone()[0])
    except BaseException:
        # an open transaction rolls back on close: a failed step leaves the store as it was
        db.close()
        raise
    db.execute("COMMIT")
    if moved:
        db.execute("VACUUM")
    return version


# The one final shape of each sync table, written out and never computed from a store: its CREATE
# statement, each named index's CREATE statement, and the names of the indexes SQLite makes for its
# keys, all with runs of whitespace as one space. Comparing the statements compares everything they
# say (types, defaults, constraints, collation, partial-index conditions), so nothing is left to a
# list of properties. A store that claims schema 16 or later and holds any of these in another form,
# or any trigger on them, was made by a development build. A test holds this literal to what a new
# store and an upgraded one really make, so it cannot drift from the migrations.
FINAL_SHAPES = {
    "peer_notes": (
        (
            "CREATE TABLE peer_notes (key TEXT PRIMARY KEY, ref TEXT NOT NULL, project TEXT NOT "
            "NULL, named TEXT NOT NULL DEFAULT '', type TEXT NOT NULL, text TEXT NOT NULL DEFAULT"
            " '', target TEXT NOT NULL DEFAULT '', target_key TEXT NOT NULL DEFAULT '', at TEXT "
            "NOT NULL, origin_device TEXT NOT NULL, origin_tool TEXT NOT NULL, origin_session "
            "TEXT NOT NULL, received_at TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN "
            "('stored', 'suggested', 'accepted')), event_ref TEXT NOT NULL, accepted_ref TEXT NOT "
            "NULL DEFAULT '', via_device TEXT NOT NULL DEFAULT '')"
        ),
        {
            "peer_notes_ref": ("CREATE INDEX peer_notes_ref ON peer_notes (ref)"),
            "peer_notes_event": ("CREATE INDEX peer_notes_event ON peer_notes (event_ref)"),
        },
        ("sqlite_autoindex_peer_notes_1",),
    ),
    "peer_todos": (
        (
            "CREATE TABLE peer_todos (id TEXT PRIMARY KEY, origin_device TEXT NOT NULL, "
            "received_at TEXT NOT NULL)"
        ),
        {},
        ("sqlite_autoindex_peer_todos_1",),
    ),
    "erased_messages": (
        ("CREATE TABLE erased_messages (event_ref TEXT PRIMARY KEY)"),
        {},
        ("sqlite_autoindex_erased_messages_1",),
    ),
    "erased_notes": (
        (
            "CREATE TABLE erased_notes (key TEXT PRIMARY KEY, ref TEXT NOT NULL, event_ref TEXT "
            "NOT NULL, position INTEGER NOT NULL, project TEXT NOT NULL, hlc_ms INTEGER NOT NULL,"
            " origin_device TEXT NOT NULL, origin_tool TEXT NOT NULL, origin_session TEXT NOT "
            "NULL)"
        ),
        {},
        ("sqlite_autoindex_erased_notes_1",),
    ),
    "project_links": (
        ("CREATE TABLE project_links (link TEXT PRIMARY KEY, project TEXT NOT NULL)"),
        {},
        ("sqlite_autoindex_project_links_1",),
    ),
}


def shape_of(db: sqlite3.Connection, table: str) -> tuple:
    """A table's CREATE statement, its named indexes' statements and its key indexes' names, in
    FINAL_SHAPES's form."""

    def one_line(sql: str) -> str:
        return " ".join(sql.split())

    sql = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()["sql"]
    named, keys = {}, []
    for row in db.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ?", (table,)
    ):
        if row["sql"] is None:
            keys.append(row["name"])
        else:
            named[row["name"]] = one_line(row["sql"])
    return one_line(sql), named, tuple(sorted(keys))


def matches_final(db: sqlite3.Connection, table: str) -> bool:
    return shape_of(db, table) == FINAL_SHAPES[table]


def has_trigger_on_sync_tables(db: sqlite3.Connection) -> bool:
    marks = ",".join("?" for _ in FINAL_SHAPES)
    return (
        db.execute(
            f"SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND tbl_name IN ({marks})",
            tuple(FINAL_SHAPES),
        ).fetchone()
        is not None
    )


def refuse_development_shape(db: sqlite3.Connection, version: int) -> None:
    """A store that claims schema 16 or later was made by a development build when any sync table it
    holds is not in the final shape (FINAL_SHAPES), from 17 when one is missing, when a trigger sits
    on one, or when it holds the quarantine table. Refuse it plainly rather than read it as
    something it is not."""
    if version < 16:
        return
    tables = {
        row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    needed = set(FINAL_SHAPES) if version >= 17 else set()
    final = (
        needed <= tables
        and all(matches_final(db, table) for table in FINAL_SHAPES if table in tables)
        and not has_trigger_on_sync_tables(db)
    )
    if "peer_quarantine" in tables or not final:
        raise SchemaMismatch(
            f"This store claims schema {version} but was made by a development build of Tabstop, "
            "and this one cannot read it. Move the file aside to start a new store."
        )


def run_steps(db: sqlite3.Connection, version: int) -> tuple[int, bool]:
    """Run each step the stored version still needs. Return the version after them and whether the
    search text moved.
    """
    refuse_development_shape(db, version)

    def due(until: int) -> bool:
        return version in (0, *range(2, until))

    if version == 0:
        for statement in SCHEMA_2.split(";"):
            db.execute(statement)
    if due(3):
        upgrade(db)
    moved = version in (2, 3)
    if due(4):
        share_search_text(db)
    if due(5):
        upgrade_5(db)
    if due(6):
        upgrade_6(db)
    if due(7):
        upgrade_7(db)
    if due(8):
        upgrade_8(db, fresh=version == 0)
    later = (
        (9, upgrade_9),
        (10, upgrade_10),
        (11, upgrade_11),
        (12, upgrade_12),
        (13, upgrade_13),
        (14, upgrade_14),
        (15, upgrade_15),
        (16, upgrade_16),
        (17, upgrade_17),
        (18, upgrade_18),
        (19, upgrade_19),
    )
    for until, step in later:
        if due(until):
            step(db)
    if version == 0:
        for mark in REPAIRS:  # a new store holds nothing an older Tabstop read, so none is due
            set_meta(db, mark, 1)
    # re-read: a step moves it, and the constant must not skip a later one
    return (db.execute("PRAGMA user_version").fetchone()[0] if version else 0), moved


def create_time_indexes(db: sqlite3.Connection) -> None:
    for statement in INDEXES_11:
        db.execute(statement)


def upgrade_11(db: sqlite3.Connection) -> None:
    """Schema 10 to 11, inside the caller's transaction: where an edit was and which entry made it,
    where a test call stood in its transcript, and the indexes proof of done reads.

    Every row stays. Old rows get no path and no call position (NULL: unknown), which proof of done
    treats as uncovered until a rebuild reads the transcripts again.
    """
    for table, column, kind in NEW_COLUMNS_11:
        if not any(row["name"] == column for row in db.execute(f"PRAGMA table_info({table})")):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    create_time_indexes(db)
    db.execute("PRAGMA user_version = 11")


def create_agent_indexes(db: sqlite3.Connection) -> None:
    for statement in AGENT_INDEXES:
        db.execute(statement)


def upgrade_12(db: sqlite3.Connection) -> None:
    """Schema 11 to 12, inside the caller's transaction: what each agent run did, and which agent
    ran each test. Nothing is read here: every known transcript is listed for the readers to read
    again, so the history fills in through the normal batch path.
    """
    for statement in AGENT_TABLES:
        db.execute(statement)
    for table, column, kind in NEW_COLUMNS_12:
        if not any(row["name"] == column for row in db.execute(f"PRAGMA table_info({table})")):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    list_replay(db)
    create_agent_indexes(db)
    db.execute("PRAGMA user_version = 12")


def upgrade_13(db: sqlite3.Connection) -> None:
    """Schema 12 to 13, inside the caller's transaction: the names of the tests a run failed.

    Old runs keep NULL (read as no names); reading their transcript again fills them in.
    """
    for table, column, kind in NEW_COLUMNS_13:
        if not any(row["name"] == column for row in db.execute(f"PRAGMA table_info({table})")):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    db.execute("PRAGMA user_version = 13")


RELIST = "relist_14"  # schema 14 still has subagent files to list for a read from their first byte
RELIST_BATCH = 64  # main transcripts listed per committed batch


def upgrade_14(db: sqlite3.Connection) -> None:
    """Schema 13 to 14, inside the caller's transaction: each Claude Code subagent's turns, so its
    time is the sum of its turns and not the span from its first to its last activity.

    Turns are seen only while a file is read, so every known subagent file is owed a read from its
    first byte. This step runs in whichever hook opens the store first, so it takes the same time
    whatever the history holds: it adds the columns and a mark, and `relist` finds the files later,
    outside every hook. Until a run is read again it keeps NULL (not read) and shows what it showed,
    with a line saying its time is still being read again.
    """
    for table, column, kind in NEW_COLUMNS_14:
        if not any(row["name"] == column for row in db.execute(f"PRAGMA table_info({table})")):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    if db.execute("SELECT 1 FROM sources LIMIT 1").fetchone():  # a new store owes nothing
        set_meta(db, RELIST, 1)
    db.execute("PRAGMA user_version = 14")


def upgrade_15(db: sqlite3.Connection) -> None:
    """Schema 14 to 15, inside the caller's transaction: the to-do list's table. Every row stays."""
    for statement in TODO_TABLES:
        db.execute(statement)
    db.execute("PRAGMA user_version = 15")


def upgrade_16(db: sqlite3.Connection) -> None:
    """Schema 15 to 16, inside the caller's transaction: note IDs go from a letter and 8 hex to a
    letter and 14 hex of the same sha1. No table changes and no note is dropped.

    A note's ref is rewritten only when it is that note's own old ID, so a hand-edited row stays as
    it was. An action or saved-report row follows only when exactly one note held its old ID.
    """
    import hashlib

    from tabstop.core.notes import LEGACY_HEX, REF_HEX

    renamed: dict[str, set[str]] = {}
    for row in db.execute("SELECT session, event_ref, position, ref FROM note_rows").fetchall():
        old = row["ref"]
        full = hashlib.sha1(f"{row['event_ref']}\0{row['position']}".encode()).hexdigest()
        if len(old) == 1 + LEGACY_HEX and old[1:] == full[:LEGACY_HEX]:
            new = old[0] + full[:REF_HEX]
            db.execute(
                "UPDATE note_rows SET ref = ? WHERE session = ? AND event_ref = ? AND position = ?",
                (new, row["session"], row["event_ref"], row["position"]),
            )
            renamed.setdefault(old, set()).add(new)
    for old, news in renamed.items():
        if len(news) == 1:
            new = next(iter(news))
            db.execute("UPDATE actions SET ref = ? WHERE ref = ?", (new, old))
            db.execute(
                "UPDATE report_deps SET value = ? WHERE kind = 'note' AND value = ?", (new, old)
            )
    db.execute("PRAGMA user_version = 16")


def upgrade_17(db: sqlite3.Connection) -> None:
    """Schema 15 or 16 to 17, inside the caller's transaction: the tables for what a bundle from
    another machine brought, and for the messages an erase scrubbed. Nothing that is read today
    changes, and every row stays."""
    for statement in PEER_TABLES:
        db.execute(statement)
    db.execute("PRAGMA user_version = 17")


def legacy_attributions(db: sqlite3.Connection) -> None:
    """Backfill every unerased note row without reopening any source or changing old records."""
    from .attribution import legacy_notes
    from .states import erased_refs

    rows = db.execute("SELECT * FROM note_rows").fetchall()
    erased = erased_refs(db)
    messages = {row["event_ref"] for row in rows if row["ref"] in erased}
    legacy_notes(
        db,
        [
            row
            for row in rows
            if row["event_ref"] not in erased and row["event_ref"] not in messages
        ],
    )


def upgrade_18(db: sqlite3.Connection) -> None:
    """Create attribution relations and legacy ownership in the caller's upgrade transaction."""
    from .attribution import ownership_triggers

    for statement in ATTRIBUTION_SCHEMA.split(";"):
        db.execute(re.sub(r"CREATE (TABLE|INDEX) ", r"CREATE \1 IF NOT EXISTS ", statement))
    ownership_triggers(db)
    legacy_attributions(db)
    db.execute("PRAGMA user_version = 18")


def relist_owed(db: sqlite3.Connection) -> bool:
    return bool(meta_value(db, RELIST))


def relist(db: sqlite3.Connection) -> None:
    """Queue the subagent files schema 14 owes a read from their first byte, for the readers that
    read the whole history (the background reader, and the commands that wait for all of it)."""
    while relist_step(db):
        pass


def relist_step(db: sqlite3.Connection, limit: int = RELIST_BATCH) -> bool:
    """List the subagent files of the next `limit` Claude transcripts and queue them, in one short
    transaction that also moves the cursor: the mark holds one past the last source rowid listed,
    so a kill loses at most this batch and the next reader goes on from it. The folders are looked
    at before the write, so no lock is held while listing. Returns whether more may be left."""
    from .transactions import begin  # loaded by the readers alone, never by a hook's connect

    at = meta_value(db, RELIST)
    if not at:
        return False
    rows = db.execute(
        "SELECT rowid, path FROM sources WHERE tool = 'claude' AND rowid >= ? ORDER BY rowid "
        "LIMIT ?",
        (at, limit),
    ).fetchall()
    found = [item for row in rows for item in subagent_sizes(Path(row["path"]))]
    begin(db)
    try:
        if meta_value(db, RELIST) == at:  # another reader may have listed this batch meanwhile
            db.executemany("INSERT OR IGNORE INTO agent_replay (path, size) VALUES (?, ?)", found)
            if len(rows) == limit:
                set_meta(db, RELIST, rows[-1]["rowid"] + 1)
            else:  # all listed: the mark goes, so the store holds what it held before
                db.execute("DELETE FROM meta WHERE key = ?", (RELIST,))
        db.execute("COMMIT")
    except BaseException:
        transactions.rollback(db)
        raise
    return relist_owed(db)


def subagent_sizes(main: Path) -> list[tuple[str, int]]:
    """A main transcript's subagent files that exist, with their sizes now."""
    found = []
    for path in safewalk.subagent_files(main, "agent-"):
        try:
            found.append((str(path), path.lstat().st_size))
        except OSError:
            continue
    return found


def list_replay(db: sqlite3.Connection) -> None:
    """Queue every known main transcript and its subagent files, by listing alone. Every row stays;
    the first read of a queued file starts again from its first byte."""
    for row in db.execute("SELECT path FROM sources WHERE tool = 'claude'").fetchall():
        main = Path(row["path"])
        try:
            own = [(str(main), main.lstat().st_size)]
        except OSError:
            own = []
        db.executemany(
            "INSERT OR IGNORE INTO agent_replay (path, size) VALUES (?, ?)",
            [*own, *subagent_sizes(main)],
        )


def share_search_text(db: sqlite3.Connection) -> None:
    """Schema 3 to 4, inside the caller's transaction: search reads text from event_rows instead of
    keeping a second copy.
    """
    db.execute("DROP TABLE events_search")
    db.execute(
        "CREATE VIRTUAL TABLE events_search USING fts5(text, content='event_rows', "
        "content_rowid='id')"
    )
    db.execute("INSERT INTO events_search (events_search) VALUES ('rebuild')")
    db.execute("PRAGMA user_version = 4")


def name_store(db: sqlite3.Connection) -> None:
    """Give a store the random number that says which store a cursor came from, once.

    Only a command that reads transcripts calls it, since it writes. A contract 2 call never does.
    """
    if not db.execute("SELECT 1 FROM meta WHERE key = 'store_id'").fetchone():
        db.execute(
            "INSERT OR IGNORE INTO meta (key, value) "
            "VALUES ('store_id', abs(random()) % 1000000007 + 1)"
        )


def settled(db: sqlite3.Connection) -> bool:
    """True when ensure_tables would change nothing, so a reader that may not write can use it."""
    statements = (SKIPS, *CODEX_TABLES, *INSTALL_TABLES, *EVENT_INDEXES.split(";"))
    wanted = {name for name, _ in REPAIR_INDEXES}
    wanted |= {found.group(1) for one in statements if (found := MADE.search(one))}
    present = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    return (
        wanted <= present
        and bool(meta_value(db, "normalized_3"))
        and bool(meta_value(db, PARKED_MARK))
        and bool(meta_value(db, ERASED_FIELDS))
        and bool(meta_value(db, ERASED_NAMES))
    )


MADE = re.compile(r"\bIF NOT EXISTS\s+(\w+)")


def ensure_tables(db: sqlite3.Connection) -> None:
    """Add what a store made by an earlier build of this schema lacks, without a schema move."""
    for name, statement in REPAIR_INDEXES:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)
        ).fetchone():
            # if another writer holds the lock, the next connect makes it
            with contextlib.suppress(sqlite3.OperationalError):
                db.execute(statement)
    db.execute(SKIPS)
    for statement in (*CODEX_TABLES, *INSTALL_TABLES):
        db.execute(statement)
    for statement in EVENT_INDEXES.split(";"):
        db.execute(statement)
    for statement in LATEST_RUN_INDEXES:
        with contextlib.suppress(sqlite3.OperationalError):  # busy, so the next connect makes it
            db.execute(statement)
    normalize_stored(db)
    clear_old_erased(db)
    park_unchecked(db)


def parked_runs(db: sqlite3.Connection) -> bool:
    """Whether some test runs an older reader filed still wait for repair_10 to check them."""
    if meta_value(db, REPAIRS[-1]) == 1:
        return False
    return any(
        db.execute(f"SELECT 1 FROM {table} WHERE hidden = {int(PARKED)} LIMIT 1").fetchone()
        for table in ("test_runs", "work")
    )


def away_key(path: str) -> str:
    return "away:" + refile_key(path).split(":", 1)[1]


def away_signature(db: sqlite3.Connection, path: str) -> int:
    """What decides whether the re-read can file a transcript's waiting rows: whether it and its
    subagent files are there, their sizes and times, and which folders are on or ignored."""
    import zlib

    parts = [str(meta_value(db, "scope_generation")), str(meta_value(db, "ignore_generation"))]
    main = Path(path)
    for file in [main, *safewalk.subagent_files(main)]:
        try:
            seen = file.stat()
            readable = os.access(file, os.R_OK)  # a permission fixed changes neither size nor time
            parts.append(f"{file.name} {seen.st_size} {seen.st_mtime_ns} {readable}")
        except OSError:
            parts.append(f"{file.name} gone")
    return zlib.crc32("\n".join(parts).encode())


def note_away(db: sqlite3.Connection, path: str) -> None:
    """Remember the state a transcript was in when its rows were set to wait as away."""
    set_meta(db, away_key(path), away_signature(db, path))


def away_back(db: sqlite3.Connection) -> bool:
    """Whether a transcript whose rows wait as away has changed since they were set to wait, such
    as a file come back or a folder turned on, so the re-read may file them now. One that has not
    changed starts no reader, as the re-read would only fail the same way again."""
    if meta_value(db, REPAIRS[-1]) == 1:
        return False
    paths = {
        row[0]
        for row in db.execute(f"SELECT DISTINCT source FROM test_runs WHERE hidden = {int(AWAY)}")
    }
    paths |= {
        row[0]
        for row in db.execute(
            "SELECT path FROM sources WHERE session IN "
            f"(SELECT DISTINCT session FROM work WHERE hidden = {int(AWAY)})"
        )
    }
    # a test call still waiting for its result keeps its session open too, with no row to wait
    paths |= {
        row[0]
        for row in db.execute("SELECT DISTINCT source FROM pending_tests")
        if meta_value(db, away_key(row[0])) is not None
    }
    return any(meta_value(db, away_key(path)) != away_signature(db, path) for path in paths)


def park_unchecked(db: sqlite3.Connection) -> None:
    """Once per store, on connect: set aside the test runs an older reader filed, until repair_10
    has checked the folder each one ran in.

    An older reader filed every run under the session's start folder, so a run in another folder,
    such as `cd ~/other && pytest`, counted for the wrong project. Reading a whole transcript again
    takes a while and runs in the background, so until it reaches a run, the run is in no project,
    the same as one whose folder is not known, and so are its edits, which the older reader stored
    with no file name and never as outside the project. A row whose transcript is gone now waits
    as away, left out the same way, and is checked if the transcript comes back. The repair lets
    each row back once it has checked it.
    """
    if meta_value(db, PARKED_MARK):
        return
    from .paths import owning_session

    db.execute("BEGIN IMMEDIATE")
    try:
        if not meta_value(db, PARKED_MARK):
            if meta_value(db, REPAIRS[-1]) != 1:
                for path, session in db.execute(
                    "SELECT path, session FROM sources WHERE read_to > 0 AND tool != 'codex'"
                ).fetchall():
                    if meta_value(db, refile_key(path)) == 1:
                        continue
                    state = PARKED if Path(path).exists() else AWAY
                    if state == AWAY:
                        note_away(db, path)
                    db.execute(
                        "UPDATE test_runs SET hidden = ? WHERE source = ? AND hidden = 0",
                        (state, owning_session(Path(path))[1]),
                    )
                    # its edits were filed the same way, with no file name and never as outside
                    db.execute(
                        "UPDATE work SET hidden = ? WHERE session = ? AND hidden = 0",
                        (state, session),
                    )
            set_meta(db, PARKED_MARK, 1)
        db.execute("COMMIT")
    except BaseException:
        transactions.rollback(db)
        raise


def upgrade_19(db: sqlite3.Connection) -> None:
    """Schema 18 to 19 adds local gate evidence, preserving every existing row."""
    for statement in GATE_TABLES:
        db.execute(statement)
    db.execute("PRAGMA user_version = 19")

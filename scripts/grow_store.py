#!/usr/bin/env python3
"""Grow a COPY of a Tabstop store by an integer factor. Never touches the live store: it refuses
  anything under ~/.local/share.

--mode unrelated  every session is copied factor-1 more times, in the same folders and projects
  (history that has nothing to do with the project being read).
--mode project    only the sessions that have events in --project are copied (growth inside the
  requested project).

Copy k (1..factor-1) of a session gets the id `<session>~g<k>`. Everything that points at a
  copied row is remapped to the same copy: note refs and
targets, event refs (events, notes, work, test runs, pending tests, problems), action refs,
  test-run refs, problem folders, source paths.
Sequence values keep their order: copy k adds k * (old top) to every positive
  `seq`/`changed_seq`, and `meta.seq` becomes factor * old top, so they
stay unique and the delivery order is preserved. Delivered cursors of copies are set to the new
  top (the copies are caught up).
Not copied: reports and their dependencies, transcript read cursors (`test_cursors`,
  `source_ranges`), meta counters other than `seq`; source read
errors are not carried (their problem rows are copied instead). Scope, ignore, rebuild and
  generation metadata are untouched."""

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def refuse_live(path: Path) -> None:
    live = (Path.home() / ".local" / "share").resolve()
    resolved = path.resolve()
    if resolved == live or live in resolved.parents:
        raise SystemExit(f"refusing to use a store under {live}: pass a copy")


def columns(db, table):
    return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]


def copy_rows(db, table, source_where, overrides, skip=("id",)):
    """INSERT INTO table SELECT <columns with overrides> FROM table WHERE source_where, for the

    original rows only."""
    cols = [c for c in columns(db, table) if c not in skip]
    select = ", ".join(overrides.get(c, c) for c in cols)
    db.execute(
        f"INSERT INTO {table} ({', '.join(cols)}) SELECT {select} FROM {table} WHERE {source_where}"
    )


def grow(db, factor: int, mode: str, project: str | None) -> dict:
    top0 = db.execute("SELECT value FROM meta WHERE key = 'seq'").fetchone()[0]
    if mode == "project":
        if not project:
            raise SystemExit("--mode project needs --project")
        sessions = "SELECT DISTINCT session FROM event_rows WHERE project = ?"
        args = (project,)
    else:
        sessions = (
            "SELECT session FROM event_rows UNION SELECT session FROM note_rows "
            "UNION SELECT session FROM work UNION SELECT session FROM sources"
        )
        args = ()
    db.execute("CREATE TEMP TABLE sel_sessions (session TEXT PRIMARY KEY)")
    db.execute(f"INSERT OR IGNORE INTO sel_sessions {sessions}", args)
    db.execute("CREATE TEMP TABLE sel_notes (ref TEXT PRIMARY KEY)")
    db.execute(
        "INSERT OR IGNORE INTO sel_notes SELECT ref FROM note_rows WHERE session IN (SELECT "
        "session FROM sel_sessions)"
    )
    db.execute("CREATE TEMP TABLE sel_events (ref TEXT PRIMARY KEY)")
    db.execute(
        "INSERT OR IGNORE INTO sel_events SELECT ref FROM event_rows WHERE session IN (SELECT "
        "session FROM sel_sessions)"
    )
    max_event = db.execute("SELECT COALESCE(MAX(id), 0) FROM event_rows").fetchone()[0]
    in_sel = "session IN (SELECT session FROM sel_sessions)"
    original_problems = [r["id"] for r in db.execute(f"SELECT id FROM problems WHERE {in_sel}")]
    for k in range(1, factor):
        s = f"'~g{k}'"
        off = k * top0

        def seq(column="seq", off=off):
            return f"CASE WHEN {column} > 0 THEN {column} + {off} ELSE 0 END"

        copy_rows(
            db,
            "event_rows",
            in_sel,
            {"ref": f"ref || {s}", "session": f"session || {s}", "seq": seq()},
        )
        copy_rows(
            db,
            "note_rows",
            in_sel,
            {
                "session": f"session || {s}",
                "event_ref": f"event_ref || {s}",
                "ref": f"ref || {s}",
                "target": (
                    "CASE WHEN target IN (SELECT ref FROM sel_notes) "
                    f"THEN target || {s} ELSE target END"
                ),
                "seq": seq(),
            },
        )
        copy_rows(
            db, "work", in_sel, {"session": f"session || {s}", "ref": f"ref || {s}", "seq": seq()}
        )
        copy_rows(
            db,
            "test_runs",
            in_sel,
            {
                "session": f"session || {s}",
                "ref": f"ref || {s}",
                "event_ref": f"event_ref || {s}",
                "seq": seq(),
                "changed_seq": seq("changed_seq"),
            },
        )
        copy_rows(
            db,
            "pending_tests",
            in_sel,
            {"ref": f"ref || {s}", "session": f"session || {s}", "event_ref": f"event_ref || {s}"},
        )
        copy_rows(
            db,
            "sources",
            in_sel,
            {"path": f"path || {s}", "session": f"session || {s}", "error": "''"},
        )
        copy_rows(
            db,
            "actions",
            "ref IN (SELECT ref FROM sel_notes) OR ref IN (SELECT ref FROM sel_events)",
            {"ref": f"ref || {s}", "seq": seq()},
        )
        problem_cols = [c for c in columns(db, "problems") if c != "id"]
        for pid in original_problems:
            sel = ", ".join(
                {
                    "session": f"session || {s}",
                    "event_ref": f"CASE WHEN event_ref = '' THEN '' ELSE event_ref || {s} END",
                    "src_path": f"CASE WHEN src_path = '' THEN '' ELSE src_path || {s} END",
                    "seq": seq(),
                }.get(c, c)
                for c in problem_cols
            )
            new = db.execute(
                f"INSERT INTO problems ({', '.join(problem_cols)}) SELECT {sel} FROM problems "
                "WHERE id = ?",
                (pid,),
            ).lastrowid
            db.execute(
                "INSERT INTO problem_folders SELECT ?, cwd FROM problem_folders WHERE problem = ?",
                (new, pid),
            )
        db.execute(
            f"INSERT OR REPLACE INTO delivered (session, seq) SELECT session || {s}, 0 FROM "
            f"delivered WHERE {in_sel}"
        )
    new_top = top0 * factor
    db.execute("UPDATE meta SET value = ? WHERE key = 'seq'", (new_top,))
    db.execute("UPDATE delivered SET seq = ? WHERE session LIKE '%~g%'", (new_top,))
    fts = db.execute("SELECT sql FROM sqlite_master WHERE name = 'events_search'").fetchone()
    if fts and "content=" in fts[0].replace(" ", ""):
        db.execute("INSERT INTO events_search (events_search) VALUES ('rebuild')")
    else:
        db.execute(
            "INSERT INTO events_search (rowid, text) SELECT id, text FROM event_rows WHERE id > ?",
            (max_event,),
        )
    return {
        "events": db.execute("SELECT count(*) FROM event_rows").fetchone()[0],
        "notes": db.execute("SELECT count(*) FROM note_rows").fetchone()[0],
        "work": db.execute("SELECT count(*) FROM work").fetchone()[0],
        "top": new_top,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--store", required=True, help="a COPY of a real store; it is only read")
    parser.add_argument("--out", required=True, help="the grown copy to write (must not exist)")
    parser.add_argument("--factor", type=int, default=10)
    parser.add_argument("--mode", choices=("unrelated", "project"), default="unrelated")
    parser.add_argument("--project", help="project id for --mode project")
    options = parser.parse_args()
    store, out = Path(options.store), Path(options.out)
    refuse_live(store)
    refuse_live(out)
    if options.factor < 1:
        raise SystemExit("--factor must be at least 1")
    if not store.exists():
        raise SystemExit(f"no such store: {store}")
    if out.exists():
        raise SystemExit(f"{out} exists: refusing to overwrite")
    source = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    target = sqlite3.connect(out)
    source.backup(target)
    source.close()
    target.close()
    from tabstop.store import connection

    db = connection.connect(out)
    db.execute("BEGIN IMMEDIATE")
    try:
        counts = grow(db, options.factor, options.mode, options.project)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        db.close()
        out.unlink(missing_ok=True)
        raise
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    print(f"{out}: " + ", ".join(f"{k}={v:,}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

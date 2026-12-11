"""Keep a turn that involves an ignored folder out of the store, whole.

A turn is private when it names an ignored folder anywhere in its records, touches one through a
link, or tags a note with an ignored project. Private turns leave one attribution row with no text,
so a later read does not bring them back. Nothing here records or prints an ignored folder's name.
"""

import json
import os
import re
import sqlite3
import zlib
from pathlib import Path

from tabstop.core import projects
from tabstop.core.slim import dataclass

from . import checkpoint
from .meta import meta_value, set_meta
from .scope import ignored_paths

TAG = re.compile(
    r"^\s*tabstop(?:\[([^\]]*)\])?[ \t]+\w+(?:[ \t]+\[([^\]]*)\])?[ \t]*:", re.MULTILINE
)


def spellings(paths) -> tuple[str, ...]:
    """Each folder as it was ignored and as it resolves now, since a turn may show either."""
    return tuple(sorted({one for path in paths for one in (path, os.path.realpath(path))} - {""}))


def stamp(db: sqlite3.Connection) -> int:
    """A number that changes when the ignored folders do, and 0 when there are none."""
    paths = sorted(ignored_paths(db))
    return (zlib.crc32("\0".join(paths).encode("utf-8", "surrogatepass")) or 1) if paths else 0


@dataclass
class Exclusions:
    """The ignored folders, as one read of one transcript checks them."""

    roots: tuple[str, ...]
    names: frozenset[str]

    def mentions(self, value) -> bool:
        """Whether any string anywhere in a record names an ignored folder or project."""
        todo = [value]
        while todo:
            one = todo.pop()
            if isinstance(one, str):
                if any(root in one for root in self.roots) or self.tagged(one):
                    return True
            elif isinstance(one, dict):
                todo.extend(one.keys())
                todo.extend(one.values())
            elif isinstance(one, list):
                todo.extend(one)
        return False

    def tagged(self, text: str) -> bool:
        if not self.names or "tabstop" not in text:
            return False
        return any(
            name.strip().casefold() in self.names
            for found in TAG.findall(text)
            for group in found
            for name in group.split(",")
        )

    def covers(self, path: str) -> bool:
        """Whether a tool's path leads into an ignored folder, by its own route or through links."""
        from . import resolution

        physical = resolution.physical_path(path)
        routes = [os.path.abspath(path), physical]
        if physical:
            routes.append(resolution.roots_of(physical)[1])
        return any(projects.is_ignored(route, list(self.roots)) for route in routes if route)


def exclusions(db: sqlite3.Connection) -> Exclusions | None:
    """What to check turns against, or None when no folder is ignored, which costs one query."""
    paths = ignored_paths(db)
    if not paths:
        return None
    return Exclusions(*excluded(db, paths))


def excluded(db: sqlite3.Connection, paths) -> tuple[tuple[str, ...], frozenset[str]]:
    """The spellings of these folders, and the names a note tag could call their projects by."""
    from tabstop.core.viewprojects import unique_names

    from . import resolution

    roots = spellings(paths)
    registered = [row[0] for row in db.execute("SELECT path FROM project_paths ORDER BY path")]
    names = unique_names({path: path for path in registered})
    hidden = [path for path in registered if projects.is_ignored(path, list(roots))]
    found = {projects.base_name(path).casefold() for path in (*roots, *hidden)}
    found |= {names[path].casefold() for path in hidden}
    # a name that still belongs to a project that shows is that project's
    return roots, frozenset(found - set(resolution.aliases(db)) - {""})


def key(session: str) -> str:
    return f"suppressed:{session}"


def lifted(db: sqlite3.Connection, session: str) -> bool:
    """Whether turns of this session were left out under a set of ignored folders that has changed
    since, so its transcript must be read again from the start."""
    held = meta_value(db, key(session))
    return held is not None and held != stamp(db)


def holding(db: sqlite3.Connection, project: str) -> bool:
    """Whether a conversation of this project has a turn under way that is being kept out until it
    ends, which only happens while a folder is ignored."""
    if not ignored_paths(db):
        return False
    for row in db.execute(
        "SELECT path, read_to FROM sources WHERE project = ? ORDER BY read_at DESC LIMIT 20",
        (project,),
    ):
        try:
            if os.stat(row["path"]).st_size > row["read_to"]:
                return True
        except OSError:
            continue
    return False


def remember(db: sqlite3.Connection, session: str, private: bool, whole: bool) -> None:
    """Note that this read left turns out, or that a whole new read left out none."""
    if private:
        set_meta(db, key(session), stamp(db))
    elif whole:
        db.execute("DELETE FROM meta WHERE key = ?", (key(session),))


def drop(db: sqlite3.Connection, session: str, start: int, end: int | None) -> bool:
    """Remove everything stored from one stretch of a transcript. Inside the caller's transaction,
    which settles the journal after it commits. True when something was removed."""
    span, args = "session = ? AND byte >= ?", [session, start]
    if end is not None:
        span, args = span + " AND byte < ?", [*args, end]
    after = db.execute(  # nothing when the stretch is the last one
        "SELECT MIN(at) FROM event_rows WHERE session = ? AND byte >= ? AND at != ''",
        (session, end),
    ).fetchone()[0]
    removed = drop_where(db, session, span, args, after)
    db.execute(f"DELETE FROM agent_edits WHERE {span.replace('session', 'run_id')}", args)
    return removed


def drop_where(
    db: sqlite3.Connection, session: str, span: str, args: list, after: str | None
) -> bool:
    """Remove the lines one condition picks, and what came of them. `after` is when the first line
    after them was written."""
    events = db.execute(
        f"SELECT id, ref, text, at FROM event_rows WHERE {span} ORDER BY byte", args
    ).fetchall()
    removed = bool(events)
    for event in events:
        if event["text"]:
            db.execute(
                "INSERT INTO events_search (events_search, rowid, text) VALUES ('delete', ?, ?)",
                (event["id"], event["text"]),
            )
        for table, column in (
            ("note_rows", "event_ref"),
            ("problems", "event_ref"),
            ("test_runs", "event_ref"),
            ("pending_tests", "event_ref"),
        ):
            db.execute(
                f"DELETE FROM {table} WHERE session = ? AND {column} = ?", (session, event["ref"])
            )
        db.execute("DELETE FROM event_rows WHERE id = ?", (event["id"],))
    removed |= db.execute(f"DELETE FROM work WHERE {span}", args).rowcount > 0
    # a command holds no byte, so its time places it, between this stretch's first line and the
    # first line after it
    times = [event["at"] for event in events if event["at"]]
    if times:
        for table, column in (
            ("test_runs", "session"),
            ("pending_tests", "session"),
            ("agent_commits", "run_id"),
        ):
            db.execute(
                f"DELETE FROM {table} WHERE {column} = ? AND at >= ? AND (? IS NULL OR at < ?)",
                (session, min(times), after, after),
            )
    if removed:
        db.execute("INSERT INTO events_search (events_search) VALUES ('optimize')")
        checkpoint.owe(db)
    return removed


def suppress(db: sqlite3.Connection, session: str, turn: int, end: int, start_project: str) -> None:
    """Keep only the fact that this turn was left out."""
    drop(db, session, turn, end)
    db.execute("DELETE FROM turn_evidence WHERE session = ? AND turn = ?", (session, turn))
    db.execute(
        "INSERT INTO attribution_turns VALUES (?, ?, ?, 'suppressed') ON CONFLICT (session, turn) "
        "DO UPDATE SET start_project = excluded.start_project, state = excluded.state",
        (session, turn, start_project),
    )


def named_in(path: str, names) -> bool:
    """Whether a file holds any of these names, in any case, read as bytes and not parsed."""
    from .sources import source_file

    wanted = set()
    for name in names:
        wanted |= {os.fsencode(name).lower(), json.dumps(name)[1:-1].lower().encode()}
    keep = max((len(one) for one in wanted), default=1)
    tail = b""
    with source_file(Path(path)) as file:
        while chunk := file.read(1 << 22):
            data = tail + chunk.lower()
            if any(one in data for one in wanted):
                return True
            tail = data[-keep:]
    return False


# a transcript and how far it has been read
CURSOR = "path, session, tool, inode, read_to, sample_head, sample_tail"


@dataclass
class Private:
    """What one transcript holds that involves an ignored folder."""

    source: sqlite3.Row
    spans: list[tuple[int, int]]
    lines: dict[str, int]
    moved: bool  # it was written again and not read since, so what is stored has old offsets


def private_turns(db: sqlite3.Connection, folders, seen: dict) -> list[Private]:
    """Every stretch of the transcripts that may be read which involves these folders. `seen` keeps
    the size each file was looked at, so a second look opens only what has grown."""
    from tabstop.core.safeopen import LinkedFile
    from tabstop.ingest import evidence

    from .scope import readable
    from .sources import sample_rewritten, source_file

    watch = Exclusions(*excluded(db, [*ignored_paths(db), *folders]))
    names = {os.path.basename(root) for root in watch.roots} | watch.names
    found = []
    for row in db.execute(f"SELECT {CURSOR} FROM sources").fetchall():
        path = row["path"]
        try:
            size = os.stat(path).st_size
            if seen.get(path) == size or not readable(db, Path(path)):
                continue
            seen[path] = size
            if not named_in(path, names - {""}):
                continue
            with source_file(Path(path)) as file:
                batch = evidence.scan(file, row["tool"], 0, size, complete=True, watch=watch)
                moved = sample_rewritten(row, file, os.fstat(file.fileno()))
        except (OSError, LinkedFile):
            continue  # gone, or no longer a plain file
        if spans := batch.private():
            found.append(Private(row, spans, batch.private_lines(), moved))
    return found


def remove(db: sqlite3.Connection, found: list[Private]) -> None:
    """Remove these stretches. Inside the caller's transaction."""
    from . import codex_store, ingest

    for one in found:
        session, path = one.source["session"], one.source["path"]
        now = db.execute(f"SELECT {CURSOR} FROM sources WHERE path = ?", (path,)).fetchone()
        if one.moved and now and tuple(now) == tuple(one.source):  # still not read again
            if one.source["tool"] == "codex":  # its next read replaces all of it
                codex_store.wipe(db, session, path)
                checkpoint.owe(db)
                continue
            ingest.unplace(db, session, path)
            for table in ("note_turns", "turn_evidence", "attribution_turns"):
                db.execute(f"DELETE FROM {table} WHERE session = ?", (session,))
        for ident, byte in one.lines.items():
            ingest.place(db, session, ident, byte)
        for begin, end in one.spans:
            drop(db, session, begin, end)
            for table in ("turn_evidence", "attribution_turns"):
                db.execute(
                    f"DELETE FROM {table} WHERE session = ? AND turn >= ? AND turn < ?",
                    (session, begin, end),
                )


def revoke(db: sqlite3.Connection, folders) -> None:
    """Remove the turns already stored that involve these newly ignored folders, inside the
    transaction that ignores them."""
    roots, names = excluded(db, folders)
    places = [
        (path, project)
        for path, project in db.execute("SELECT path, project FROM project_paths")
        if projects.is_ignored(path, list(roots))
    ]
    hidden = {project for _, project in places}
    check = Exclusions(roots, names)
    turns = db.execute(
        "SELECT session, turn, LEAD(turn) OVER (PARTITION BY session ORDER BY turn) AS after "
        "FROM attribution_turns"
    ).fetchall()
    for session, turn, after in turns:
        evidence = db.execute(
            "SELECT project, worktree_root FROM turn_evidence WHERE session = ? AND turn = ?",
            (session, turn),
        ).fetchall()
        span = "session = ? AND byte >= ? AND (? IS NULL OR byte < ?)"
        texts = db.execute(
            f"SELECT text, cwd, root FROM event_rows WHERE {span}", (session, turn, after, after)
        ).fetchall()
        if any(
            row["project"] in hidden or projects.is_ignored(row["worktree_root"], list(roots))
            for row in evidence
        ) or any(check.mentions(list(row)) for row in texts):
            drop(db, session, turn, after)
            for table in ("turn_evidence", "attribution_turns"):
                db.execute(f"DELETE FROM {table} WHERE session = ? AND turn = ?", (session, turn))
    revoke_lost(db, check)


def revoke_lost(db: sqlite3.Connection, check: Exclusions) -> None:
    """The same for lines a rewrite took out of their transcript (ingest.unplace). What is stored
    of them is all there is to go by, and the prompt they were counted under is their turn."""
    lost = "session = ? AND turn = ? AND byte < 0"
    for session, turn in db.execute(
        "SELECT session, turn FROM event_rows WHERE byte < 0 "
        "UNION SELECT session, turn FROM work WHERE byte < 0"
    ).fetchall():
        rows = [
            *db.execute(f"SELECT text, cwd, root FROM event_rows WHERE {lost}", (session, turn)),
            *db.execute(f"SELECT path, cwd FROM work WHERE {lost}", (session, turn)),
        ]
        if any(check.mentions(list(row)) for row in rows):
            after = db.execute(
                "SELECT MIN(at) FROM event_rows WHERE session = ? AND at > "
                f"(SELECT MAX(at) FROM event_rows WHERE {lost})",
                (session, session, turn),
            ).fetchone()[0]
            drop_where(db, session, lost, [session, turn], after)

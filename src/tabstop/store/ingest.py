"""Store events, notes and problems that a read found."""

import sqlite3

from tabstop.core import textclean
from tabstop.core.notes import Problem, cut, parse_reply
from tabstop.core.projects import (
    Scope,
    is_ignored,
)
from tabstop.ingest.transcript import without_footer

from .meta import stable_seq
from .migrations import time_key
from .resolution import registered_identity
from .sources import Stamp, source_of
from .transactions import writing


def record_problem(
    db: sqlite3.Connection,
    session: str,
    kind: str,
    detail: str,
    at: str,
    event_ref: str = "",
    src_path: str | None = None,
    folders: list[str] | None = None,
) -> None:
    """Store a problem once, numbered for delivery, with the provenance it is authorized by when
    read: the exact source path, and for an event-level problem the folder of its event, for a
    source- level one the folders the session's lines ran in plus its source's own folder.
    """
    db.execute(
        "INSERT OR IGNORE INTO problems (session, event_ref, kind, detail, at, seq) VALUES "
        "(?,?,?,?,?,?)",
        (
            session,
            event_ref,
            kind,
            detail,
            at,
            stable_seq(db, f"p|{session}|{event_ref}|{kind}|{detail}"),
        ),
    )
    row = db.execute(
        "SELECT id, prov FROM problems WHERE session = ? AND event_ref = ? AND kind = ? AND "
        "detail = ?",
        (session, event_ref, kind, detail),
    ).fetchone()
    if row is None or row["prov"]:
        return
    path = source_of(db, session) if src_path is None else src_path
    if event_ref:
        found = db.execute(
            "SELECT cwd FROM event_rows WHERE session = ? AND ref = ? LIMIT 1", (session, event_ref)
        ).fetchone()
        if found is not None:
            # the problem also rests on another line (a rewrite shown against the first text): that
            # line's folder must be allowed too
            add_problem_folders(db, row["id"], folders or [])
            db.execute(
                "UPDATE problems SET src_path = ?, cwd = ?, prov = 1 WHERE id = ?",
                (path, found["cwd"], row["id"]),
            )
        return
    if folders is None:
        folders = session_folders(db, session)
    if path and folders:
        add_problem_folders(db, row["id"], folders)
        db.execute("UPDATE problems SET src_path = ?, prov = 1 WHERE id = ?", (path, row["id"]))


def add_problem_folders(db: sqlite3.Connection, problem: int, folders: list[str]) -> None:
    """Record the folders a problem rests on, each once."""
    db.executemany(
        "INSERT OR IGNORE INTO problem_folders (problem, cwd) VALUES (?, ?)",
        [(problem, folder) for folder in folders],
    )


def session_folders(db: sqlite3.Connection, session: str) -> list[str]:
    """The folders a session's lines and file changes ran in, plus its source's own."""
    return [
        r[0]
        for r in db.execute(
            "SELECT DISTINCT cwd FROM event_rows WHERE session = ? UNION SELECT DISTINCT cwd "
            "FROM work WHERE session = ? "
            "UNION SELECT current_cwd FROM sources WHERE session = ?",
            (session, session, session),
        )
    ]


def codex_message_erased(db: sqlite3.Connection, session: str, event) -> bool:
    """Whether an erase remembered this Codex message by its fingerprint. The one gate every write
    of a Codex message's text passes, whatever ID the message arrives under."""
    if not session.startswith("codex:"):
        return False
    from tabstop.ingest import codex

    _, home_id, ident = session.split(":", 2)
    found = codex.fingerprint(home_id, ident, codex.role_of(event.who, event.how), event.text)
    return (
        db.execute("SELECT 1 FROM codex_erased WHERE fingerprint = ?", (found,)).fetchone()
        is not None
    )


GONE = 1 << 62


def unplace(db: sqlite3.Connection, session: str, source: str) -> None:
    """A transcript was written again, so its lines are no longer where they were. Each is placed
    when it is read again. One that is no longer there keeps an offset below zero, in order."""
    for table in ("event_rows", "work"):
        db.execute(
            f"UPDATE {table} SET byte = byte - ? WHERE session = ? AND byte >= 0", (GONE, session)
        )
    for table in ("test_runs", "pending_tests"):  # a subagent's are in a file of its own
        db.execute(
            f"UPDATE {table} SET call_byte = call_byte - ? WHERE session = ? AND source = ? "
            "AND agent = '' AND call_byte >= 0",
            (GONE, session, source),
        )


def place(db: sqlite3.Connection, session: str, uuid: str, byte: int) -> None:
    """Say where one line of a transcript is now, for all that was stored from it."""
    for table in ("event_rows", "work"):
        db.execute(
            f"UPDATE {table} SET byte = ? WHERE session = ? AND byte < 0 "
            "AND (ref = ? OR (ref >= ? AND ref < ?))",
            (byte, session, uuid, f"{uuid}:0", f"{uuid}:~"),
        )


def store_event(
    db: sqlite3.Connection,
    session: str,
    event,
    erased: set[str],
    ignored: list[str],
    scope: Scope | None = None,
    stamp: Stamp | None = None,
) -> bool:
    """Store one event and its notes once. A line already stored never changes, and a different text
    is reported. With a scope, a line that ran outside the chosen folders is left out, whatever else
    its file holds.
    """
    if stamp is None:  # one event outside a batch: its own one-number block, flushed at once
        with writing(db):
            own = Stamp(db, 1)
            result = store_event(db, session, event, erased, ignored, scope, own)
            own.flush()
            return result
    if is_ignored(event.cwd, ignored) or is_ignored(event.root, ignored):
        return False
    if scope is not None and not scope.allows("" if event.inherited else event.cwd, event.root):
        return False
    if codex_message_erased(db, session, event):
        return False
    held = db.execute(
        "SELECT text, byte FROM event_rows WHERE session = ? AND ref = ?", (session, event.ref)
    ).fetchone()
    if held:
        if held["byte"] < 0:
            place(db, session, event.ref, event.byte)
        report_rewrite(db, session, event, held["text"])
        return True
    root, project = registered_identity(db, event.cwd, event.root)
    if root:
        db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            (root, project),
        )
    parsed, problems = (
        parse_reply(event.text, event.ref, retain_malformed=True)
        if event.how == "reply"
        else ([], [])
    )
    parsed, refused = admitted(parsed)
    problems += [Problem("bad-line", cut(f"tabstop {note.type} {note.text}")) for note in refused]
    wiped = event.ref in erased or any(note.ref in erased for note in parsed)
    cursor = insert_event(db, session, event, project, wiped, stamp)
    if not wiped:
        db.execute(
            "INSERT INTO events_search (rowid, text) VALUES (?, ?)", (cursor.lastrowid, event.text)
        )
    add_notes(db, session, event.ref, project, event.at, parsed, erased)
    for problem in [] if wiped else problems:
        record_problem(db, session, problem.kind, problem.detail, event.at, event.ref)
    return True


def report_rewrite(db: sqlite3.Connection, session: str, event, held_text: str) -> None:
    """Report a stored line whose transcript text changed; the first text stands."""
    old = without_footer(held_text) if event.how == "reply" else held_text
    if old and old != event.text:
        record_problem(
            db,
            session,
            "changed-text",
            f"{event.ref} was rewritten in its transcript, the first text stands",
            event.at,
            event.ref,
            folders=[event.cwd],
        )


def insert_event(
    db: sqlite3.Connection, session: str, event, project: str, wiped: bool, stamp: Stamp
) -> sqlite3.Cursor:
    """Insert the event's row, with its text blank when it was erased."""
    return db.execute(
        "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, at_key, who, how, "
        "text, byte, seq) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            event.ref,
            session,
            project,
            event.root,
            event.cwd,
            event.turn,
            event.at,
            time_key(event.at),
            event.who,
            event.how,
            "" if wiped else event.text,
            event.byte,
            stamp.next(event.cwd),
        ),
    )


def admitted(parsed: list) -> tuple[list, list]:
    """Split a reply's new notes into those admitted and those refused, by textclean.admit. A
    refused note is reported and never stored, and one stored before admission stays as it is."""
    kept = [note for note in parsed if note.type == "done" or textclean.admit(note.text)]
    return kept, [note for note in parsed if note not in kept]


def add_notes(
    db: sqlite3.Connection,
    session: str,
    event_ref: str,
    project: str,
    at: str,
    parsed: list,
    erased: set[str],
) -> None:
    """Store a reply's parsed notes, each once: a note already stored for a place stays as is."""
    from .attribution import legacy_notes

    if not db.in_transaction:
        with writing(db):
            add_notes(db, session, event_ref, project, at, parsed, erased)
        return
    # one erased note takes the whole message with it, so none of its notes comes back
    wiped = event_ref in erased or any(note.ref in erased for note in parsed)
    for note in admitted(parsed)[0]:
        text = "" if wiped else note.text
        target = "" if wiped else note.target
        named = "" if wiped else note.project
        inserted = db.execute(
            "INSERT OR IGNORE INTO note_rows (session, event_ref, position, ref, project, named, "
            "type, text, target, at, seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                session,
                event_ref,
                note.position,
                note.ref,
                project,
                named,
                note.type,
                text,
                target,
                at,
                stable_seq(db, f"n|{session}|{event_ref}|{note.position}"),
            ),
        )
        if inserted.rowcount and not wiped:
            legacy_notes(
                db,
                db.execute(
                    "SELECT * FROM note_rows WHERE session = ? AND event_ref = ? AND position = ?",
                    (session, event_ref, note.position),
                ).fetchall(),
            )


def store_work(
    db: sqlite3.Connection,
    session: str,
    work,
    ignored: list[str],
    scope: Scope | None = None,
    stamp: Stamp | None = None,
    erased: frozenset | set = frozenset(),
) -> None:
    """Remember one file-changing tool call and where it ran, unless that is outside the chosen
    folders or its entry was erased.
    """
    if stamp is None:
        with writing(db):
            own = Stamp(db, 1)
            store_work(db, session, work, ignored, scope, own, erased)
            own.flush()
            return
    if work.event_ref in erased:
        return
    if is_ignored(work.cwd, ignored) or is_ignored(work.root, ignored):
        return
    if scope is not None and not scope.allows(work.cwd, work.root):
        return
    root, project = registered_identity(db, work.cwd, work.root)
    if root:
        db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            (root, project),
        )
    new = db.execute(
        "INSERT OR IGNORE INTO work (session, ref, turn, project, cwd, at, byte, seq, path, "
        "outside, event_ref) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            session,
            work.ref,
            work.turn,
            project,
            work.cwd,
            work.at,
            work.byte,
            stamp.next(work.cwd),
            work.path,
            work.outside,
            work.event_ref,
        ),
    )
    if not new.rowcount:
        place(db, session, work.ref, work.byte)

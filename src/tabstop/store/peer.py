"""Writes for what a bundle from another machine brings. Each function is one step of an import,
run inside the import's one write transaction."""

import sqlite3
from itertools import groupby

from tabstop.core.notes import Note
from tabstop.core.projects import project_id
from tabstop.ingest.transcript import Event

from .ingest import add_notes, insert_event
from .sources import Stamp
from .states import erased_refs, message_erased

PREFIX = "imp-"
COLON = chr(58)  # the note line is syntax, not a sentence of ours


def session_of(device: str) -> str:
    return PREFIX + device[:8]


def admitted(db: sqlite3.Connection, items: list[dict]) -> list[dict]:
    """The items whose note and whose message no erase has reached. This is the gate every write of
    a message's text here passes, whatever the plan said, so a write path that forgets it still
    cannot bring an erased message back."""
    erased = erased_refs(db)
    return [
        item
        for item in items
        if item["ref"] not in erased and not message_erased(db, item["event_ref"])
    ]


def store_notes(
    db: sqlite3.Connection, root: str, notes: list[dict], received: str, via: str
) -> None:
    """Store notes as replies of a session named for the device they came from, so every reader
    treats them like any note. A note keeps the ID it had, since that is made from where it was
    written, not from where it was stored. Where each came from is kept in peer_notes."""
    notes = admitted(db, notes)
    if not notes:
        return
    for item in notes:  # a note already stored means another import of the file got here first
        if db.execute(
            "SELECT 1 FROM peer_notes WHERE key = ? UNION ALL "
            "SELECT 1 FROM note_rows WHERE ref = ? LIMIT 1",
            (item["key"], item["ref"]),
        ).fetchone():
            raise sqlite3.IntegrityError("UNIQUE constraint failed" + chr(58) + " peer_notes.key")
    project = project_id(root)
    db.execute("INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (root, project))
    stamp = Stamp(db, len(notes) + 1)
    ordered = sorted(notes, key=lambda item: (item["origin"]["device"], item["event_ref"]))
    for (device, event_ref), group in groupby(
        ordered, key=lambda item: (item["origin"]["device"], item["event_ref"])
    ):
        group_list = sorted(group, key=lambda item: item["position"])
        session = session_of(device)
        lines = [f"tabstop {item['type']}{COLON} {item['text']}" for item in group_list]
        held = db.execute(
            "SELECT id, text FROM event_rows WHERE session = ? AND ref = ? AND project = ?",
            (session, event_ref, project),
        ).fetchone()
        if held is not None:  # a later bundle adds notes to a message an earlier one began
            _append_lines(db, held, lines)
        else:
            turn = db.execute(
                "SELECT COALESCE(MAX(turn), 0) + 1 FROM event_rows WHERE session = ?", (session,)
            ).fetchone()[0]
            event = Event(
                ref=event_ref,
                who="ai",
                how="reply",
                text="\n".join(lines),
                at=group_list[0]["at"],
                byte=0,
                cwd=root,
                root=root,
                turn=turn,
            )
            cursor = insert_event(db, session, event, project, False, stamp)
            db.execute(
                "INSERT INTO events_search (rowid, text) VALUES (?, ?)",
                (cursor.lastrowid, event.text),
            )
        parsed = [
            Note(
                item["ref"],
                "",  # bound to the import target, whatever the bundle names
                item["type"],
                item["text"],
                item["target"],
                item["position"],
            )
            for item in group_list
        ]
        add_notes(db, session, event_ref, project, group_list[0]["at"], parsed, set())
        for item in group_list:
            _remember(db, item, project, "stored", received, via=via)
    stamp.flush()


def _append_lines(db: sqlite3.Connection, held, lines: list[str]) -> None:
    """Add lines to an imported message, keeping the search index in step with its text."""
    text = "\n".join([held["text"], *lines]) if held["text"] else "\n".join(lines)
    if held["text"]:
        db.execute(
            "INSERT INTO events_search (events_search, rowid, text) VALUES ('delete', ?, ?)",
            (held["id"], held["text"]),
        )
    db.execute("UPDATE event_rows SET text = ? WHERE id = ?", (text, held["id"]))
    db.execute("INSERT INTO events_search (rowid, text) VALUES (?, ?)", (held["id"], text))


def _remember(
    db, item: dict, project: str, state: str, received: str, text: str = "", *, via: str
) -> None:
    """One row of provenance. The text is kept only for a suggestion: a stored note's text is in
    note_rows, where an erase reaches it."""
    origin = item["origin"]
    if not via:
        raise ValueError("a peer note needs the device whose file brought it")
    db.execute(
        "INSERT OR IGNORE INTO peer_notes (key, ref, project, named, type, text, target, "
        "target_key, at, origin_device, origin_tool, origin_session, received_at, state, "
        "event_ref, via_device) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            item["key"],
            item["ref"],
            project,
            item["named"] if state != "stored" else "",
            item["type"],
            text,
            item["target"] if state != "stored" else "",
            item["target_key"],
            item["at"],
            origin["device"],
            origin["tool"],
            origin["session"],
            received,
            state,
            item["event_ref"],
            via,  # the device whose signed file brought it, never guessed
        ),
    )


def suggest_rule(db: sqlite3.Connection, project: str, item: dict, received: str, via: str) -> None:
    """Keep a rule from a bundle as a suggestion. It is not a note, so no card and no status shows
    it as a rule until its owner accepts it here."""
    if admitted(db, [item]):
        _remember(db, item, project, "suggested", received, item["text"], via=via)


def store_todo(db: sqlite3.Connection, project: str, item: dict, received: str) -> None:
    db.execute(
        "INSERT INTO todos (id, project, text, who, added_at, touched_at, done_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (
            item["id"],
            project,
            item["text"],
            item["who"],
            item["added_at"],
            item["touched_at"],
            item["done_at"],
        ),
    )
    db.execute(
        "INSERT OR IGNORE INTO peer_todos (id, origin_device, received_at) VALUES (?,?,?)",
        (item["id"], item["origin"]["device"], received),
    )


def update_todo(db: sqlite3.Connection, project: str, item: dict) -> None:
    db.execute(
        "UPDATE todos SET text = ?, who = ?, touched_at = ?, done_at = ? "
        "WHERE id = ? AND project = ?",
        (item["text"], item["who"], item["touched_at"], item["done_at"], item["id"], project),
    )


def still_suggested(db: sqlite3.Connection, seen) -> bool:
    """Whether a suggestion read earlier is still the same, unerased, suggested rule. Read inside
    the write transaction that would accept it: an erase that came in between blanks its text and
    records its message and note as erased."""
    from .states import erased_sources, message_erased

    now = db.execute(
        "SELECT * FROM peer_notes WHERE key = ? AND state = 'suggested' AND text != ''",
        (seen["key"],),
    ).fetchone()
    return (
        now is not None
        and now["text"] == seen["text"]
        and now["ref"] not in erased_sources(db)
        and not message_erased(db, now["event_ref"])
    )


def linked_project(db: sqlite3.Connection, device: str, source: str) -> str:
    """The local project a file's source project was linked to, or empty."""
    row = db.execute(
        "SELECT project FROM project_links WHERE link = ?", (f"{device}/{source}",)
    ).fetchone()
    return row["project"] if row else ""


def link_project(db: sqlite3.Connection, device: str, source: str, project: str) -> None:
    """Keep that the source project is this one, replacing a link that pointed elsewhere. Inside the
    import's write transaction, after `importing.apply_import` has checked the link is still the
    one the person was shown."""
    db.execute(
        "INSERT INTO project_links (link, project) VALUES (?,?) "
        "ON CONFLICT(link) DO UPDATE SET project = excluded.project",
        (f"{device}/{source}", project),
    )


def mark_accepted(db: sqlite3.Connection, ref: str, project: str, own_ref: str) -> None:
    """The suggestion became the rule `own_ref`. It is kept, so an erase of the source reaches the
    accepted copy too."""
    db.execute(
        "UPDATE peer_notes SET state = 'accepted', accepted_ref = ? WHERE ref = ? AND project = ? "
        "AND state = 'suggested'",
        (own_ref, ref, project),
    )


def remember_erase(db: sqlite3.Connection, project: str, item: dict) -> None:
    """Keep where an imported tombstone's note was written, held here or not, so this store's own
    export passes the erase on. IDs, a time and an origin only: no text."""
    origin = item["origin"]
    db.execute(
        "INSERT OR IGNORE INTO erased_notes (key, ref, event_ref, position, project, hlc_ms, "
        "origin_device, origin_tool, origin_session) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            item["key"],
            item["ref"],
            item["event_ref"],
            item["position"],
            project,
            item["hlc"][0],
            origin["device"],
            origin["tool"],
            origin["session"],
        ),
    )

"""Resolve a typed id to a note or message and check that the user may act on it."""

import sqlite3
from typing import cast

from tabstop.core.notes import NOTE_ID
from tabstop.core.projects import (
    Scope,
    ensure_allowed,
    ensure_init,
    event_in_scope,
    is_ignored,
    load_temp,
    snapshot_allowed,
    snapshot_facts,
)
from tabstop.core.projects import (
    open_snapshot as projects_open_snapshot,
)

from .errors import UnknownRef
from .scope import ignored_paths, scope_folders
from .states import ActionState, action_states, erased_refs, event_hash, note_hash, note_identity


def _authorized_event(db: sqlite3.Connection, extra: str, project: str) -> bool:
    """Whether an event of the project that the snapshot authorized (its folder in
    `allowed_folders`, or an init import its own note puts in `allowed_init`) matches `extra`: an
    existence answer is built from authorized rows only, like any count.
    """
    from tabstop.core import projects

    if (
        projects.open_snapshot(db) is None
        # outside a snapshot a table's presence is no authorization: build this operation's own
        # membership now
    ):
        scope = scope_folders(db)
        projects.authorize_init(db, scope, projects.authorize_folders(db, scope))
    return bool(
        db.execute(
            f"SELECT 1 FROM events e WHERE e.project = ? {extra} AND (e.cwd IN (SELECT cwd FROM "
            f"allowed_folders) OR (e.cwd = '' AND e.ref LIKE 'init-%' AND EXISTS "
            "(SELECT 1 FROM note_rows n JOIN allowed_init a ON a.project = n.project AND a.named "
            "= n.named WHERE n.session = e.session AND n.event_ref = e.ref))) LIMIT 1",
            (project,),
        ).fetchone()
    )


def has_project(db: sqlite3.Connection, project: str) -> bool:
    """Say whether anything the snapshot authorized was read for this project, or a note from
    another project's session is filed under it."""
    return _authorized_event(db, "", project) or bool(newest_filed(db, project))


def newest_filed(db: sqlite3.Connection, project: str) -> str:
    """When the newest note filed under a project was written, or nothing. Only a note the snapshot
    authorized counts."""
    return (
        db.execute(
            "SELECT MAX(n.at) FROM note_projects p CROSS JOIN note_rows n USING "
            "(session, event_ref, position) JOIN event_rows e ON e.session = n.session "
            f"AND e.ref = n.event_ref WHERE p.project = ? AND {AUTHORIZED_NOTE}",
            (project,),
        ).fetchone()[0]
        or ""
    )


def allowed_loaded(db: sqlite3.Connection) -> bool:
    """Whether this connection holds a snapshot's TEMP TABLE `allowed_folders` (every read surface
    loads it before its queries).
    """
    return bool(
        db.execute("SELECT 1 FROM sqlite_temp_master WHERE name = 'allowed_folders'").fetchone()
    )


def last_typed(db: sqlite3.Connection, project: str) -> str:
    """Return the user's newest words in a project, which need no note and no model to be true."""
    row = db.execute(
        "SELECT text FROM events WHERE project = ? AND who = 'you' AND how != 'script' AND text != "
        "'' "
        + ("AND cwd IN (SELECT cwd FROM allowed_folders) " if allowed_loaded(db) else "")
        + "ORDER BY at DESC, byte DESC LIMIT 1",
        (project,),
    ).fetchone()
    return row["text"] if row else ""


MIN_PREFIX = 6


SHORT_REF = 8


def short_ref(ref: str) -> str:
    """A message ID as shown to a person: its first 8 characters. A note ID stays whole, because it
    is typed into `was:` and a cut one would name more than one note.
    """
    return ref if NOTE_ID.fullmatch(ref) or len(ref) <= 12 else ref[:SHORT_REF]


def eligible_ref(db: sqlite3.Connection, ref: str, scope: list[str] | None = None) -> bool:
    """Say whether an ID names a record an ordinary command may touch: one whose text is still
    stored (not erased), that ran in a chosen project, and that is not in an ignored folder. A note
    counts by the entry it was written in.
    """
    scope = scope_folders(db) if scope is None else scope
    ignored = ignored_paths(db)
    places = db.execute(
        "SELECT cwd, root FROM event_rows WHERE ref = ? AND text != ''", (ref,)
    ).fetchall()
    if ref not in erased_refs(
        db
    ):  # a note may have no text of its own (done:), so it is judged by the entry it was written in
        places += db.execute(
            "SELECT e.cwd, e.root FROM note_rows n JOIN event_rows e ON e.session = n.session AND "
            "e.ref = n.event_ref "
            "WHERE n.ref = ? AND e.text != ''",
            (ref,),
        ).fetchall()
    if projects_open_snapshot(
        db
        # inside a snapshot the folder's verdict is the snapshot's own, not a fresh look at the
        # filesystem
    ):
        held = snapshot_allowed(db)
        return any(
            place["cwd"] in held and not is_ignored(place["root"], ignored) for place in places
        )
    return any(
        Scope(scope).allows(place["cwd"])
        and not is_ignored(place["cwd"], ignored)
        and not is_ignored(place["root"], ignored)
        for place in places
    )


def resolve_ref(db: sqlite3.Connection, ref: str, retired: bool = False) -> str:
    """Turn a unique prefix (at least 6 characters) of a stored ID into the whole ID. Only records
    an ordinary command may touch take part (in a chosen project, not erased), so a prefix never
    reaches, and an ambiguity never lists, anything out of scope.
    """
    if len(ref) < MIN_PREFIX or any(
        db.execute(f"SELECT 1 FROM {table} WHERE ref = ? LIMIT 1", (ref,)).fetchone()
        for table in ("event_rows", "note_rows")
    ):
        return ref
    scope = scope_folders(db)
    found = sorted(
        one
        for one in {
            row[0]
            for table in ("event_rows", "note_rows")
            for row in db.execute(
                f"SELECT DISTINCT ref FROM {table} WHERE ref >= ? AND ref < ?"
                + (
                    " AND type NOT IN ('open', 'done')"
                    if table == "note_rows" and not retired
                    else ""
                ),
                (ref, ref + "\U0010ffff"),
            )
        }
        if eligible_ref(db, one, scope)
    )
    if len(found) <= 1:
        return found[0] if found else ref
    length = SHORT_REF
    while length < max(map(len, found)) and len({one[:length] for one in found}) < len(found):
        length += 1
    shown = ", ".join(one[:length] for one in found[:6]) + (
        f" and {len(found) - 6} more" if len(found) > 6 else ""
    )
    error = UnknownRef(f"The prefix {ref} starts {len(found)} IDs ({shown})")
    error.next_step = "Nothing was changed. Give more characters of the one you mean."
    raise error


AUTHORIZED_MESSAGE = "e.hidden = 0 AND e.cwd IN (SELECT cwd FROM allowed_folders)"


AUTHORIZED_NOTE = (
    "e.hidden = 0 AND (e.cwd IN (SELECT cwd FROM allowed_folders) OR (e.cwd = '' AND e.ref LIKE "
    "'init-%' AND EXISTS "
    "(SELECT 1 FROM allowed_init a WHERE a.project = n.project AND a.named = n.named)))"
)


# A saved report's dependency counts for a command only while the message it read is authorized now
# (existence, collision and output checks). Erase still deletes dependent reports whatever their
# authorization (drop_reports reads report_deps directly). A saved report's dependency counts for a
# command iff the folder it was read from (recorded when the report was saved; a pre-schema-10 row
# has none) is allowed now. It never looks at whether a message, event or hidden row exists. Erase
# still deletes dependent reports whatever their authorization (drop_reports reads report_deps
# directly).
SAVED_AUTHORIZED = "(d.cwd != '' AND d.cwd IN (SELECT cwd FROM allowed_dep_folders))"


def authorize_all(db: sqlite3.Connection) -> frozenset:
    """Load the allowed folders and the allowed init-name pairs for the scope as it is now (always
    resolved fresh), for queries to join.
    """
    scope = scope_folders(db)
    allowed = ensure_allowed(
        db,
        scope,
        # inside an open snapshot (a preview's savepoint) these are the snapshot's own tables, never
        # rebuilt
    )
    ensure_init(db, scope, allowed)
    ignored = ignored_paths(db)
    facts = snapshot_facts(db)
    ok = [
        one
        for (one,) in db.execute("SELECT DISTINCT cwd FROM report_deps WHERE cwd != ''").fetchall()
        if not is_ignored(one, ignored) and event_in_scope(one, scope, facts, db=db)
    ]  # each recorded folder is decided fresh, like any folder
    load_temp(db, "allowed_dep_folders", "SELECT value AS cwd FROM json_each(?)", sorted(ok), "cwd")
    return allowed


def authorized_notes(db: sqlite3.Connection, ref: str) -> list[sqlite3.Row]:
    """The stored copies of a note whose own message ran in an authorized folder and is not hidden.
    Nothing else is a copy as far as a command can tell, so a record elsewhere neither changes an
    answer nor is counted.
    """
    authorize_all(db)
    return db.execute(
        f"SELECT n.* FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = "
        f"n.event_ref WHERE n.ref = ? AND {AUTHORIZED_NOTE}",
        (ref,),
    ).fetchall()


def authorized_texts(db: sqlite3.Connection, ref: str) -> int:
    """How many different non-empty texts the authorized, unhidden messages with this ID hold."""
    return db.execute(
        f"SELECT COUNT(DISTINCT e.text) FROM event_rows e WHERE e.ref = ? AND e.text != '' AND "
        f"{AUTHORIZED_MESSAGE}",
        (ref,),
    ).fetchone()[0]


def message_hashes(db: sqlite3.Connection, ref: str) -> set[str]:
    """The hashes of the different non-empty texts of the authorized messages with this ID."""
    return {
        event_hash(row["text"])
        for row in db.execute(
            f"SELECT DISTINCT e.text FROM event_rows e WHERE e.ref = ? AND e.text != '' "
            f"AND {AUTHORIZED_MESSAGE}",
            (ref,),
        )
    }


def shared_with_saved(db: sqlite3.Connection, ref: str, saved, copies, message: bool) -> bool:
    """Whether saved reports tie this ID to a second record: a different copy of the note or
    message than the ones stored now."""
    live = {note_hash(row) for row in copies}
    if message and not copies:
        live |= message_hashes(db, ref)
    return len(live | {row["identity"] for row in saved}) > 1


def erase_shared(db: sqlite3.Connection, parents: set[str], saved) -> bool:
    """Whether an erase would reach a message whose saved reports hold a second text."""
    for parent in parents | {row["event"] for row in saved if row["event"]}:
        held = {
            row["identity"]
            for row in db.execute(
                f"SELECT d.identity FROM report_deps d WHERE d.kind = 'event' AND d.value = ? "
                f"AND {SAVED_AUTHORIZED}",
                (parent,),
            )
        }
        held |= message_hashes(db, parent)
        if len(held - {event_hash("")}) > 1:
            return True
    return False


def refuse_unusable(db: sqlite3.Connection, ref: str, action: str, note, message, saved) -> None:
    """Raise when the ID names nothing, names a message for an action only erase allows, or is
    erased already."""
    if not note and not message and not saved:
        raise UnknownRef(f"No note or message has the ID {ref}")
    if not note and action != "erase" and not any(row["kind"] == "note" for row in saved):
        error = UnknownRef(f"{short_ref(ref)} is a message, and only erase can act on a message")
        error.next_step = f"To remove its text for good, run tabstop erase {short_ref(ref)}."
        raise error
    if (action_states(db).get(ref) or ActionState()).erased:
        error = UnknownRef(f"{short_ref(ref)} is erased, and an erase cannot be undone")
        error.reason = "erased"
        error.next_step = "Nothing more is needed for this ID"
        raise error


def check_ref(db: sqlite3.Connection, ref: str, action: str) -> None:
    """Refuse an action before anything changes, when its ID is unknown, erased, or shared by
    different records. Only authorized, unhidden records are looked at, so an ID whose records are
    all elsewhere is answered exactly like an unknown one.
    """
    copies = authorized_notes(db, ref)
    note = bool(copies)
    message = db.execute(
        f"SELECT 1 FROM event_rows e WHERE e.ref = ? AND {AUTHORIZED_MESSAGE}", (ref,)
    ).fetchone()
    parents = {row["event_ref"] for row in copies} | ({ref} if message else set())
    shared = len({note_identity(row) for row in copies}) > 1 or any(
        authorized_texts(db, parent) > 1
        for parent in (parents if action == "erase" else ({ref} if message and not note else set()))
    )
    saved = db.execute(
        f"SELECT d.kind, d.identity, d.event FROM report_deps d WHERE d.value = ? AND d.kind != "
        f"'folder' AND {SAVED_AUTHORIZED}",
        (ref,),
    ).fetchall()
    shared = shared or (bool(saved) and shared_with_saved(db, ref, saved, copies, bool(message)))
    shared = shared or (action == "erase" and erase_shared(db, parents, saved))
    if shared:
        error = UnknownRef(f"{ref} belongs to two different records, so it names neither")
        error.reason = "collision"
        error.next_step = "Nothing was changed. Use the other note's ID, or leave this one"
        raise error
    refuse_unusable(db, ref, action, note, message, saved)


def authorize_events(db: sqlite3.Connection) -> bool:
    """Load TEMP TABLE `allowed_folders` for the scope as it is now (always resolved fresh), for the
    search queries to join. Says whether the scope is everything (a message with no project may then
    show).
    """
    from tabstop.core import projects

    scope = scope_folders(db)
    projects.ensure_allowed(db, scope)  # inside a snapshot: the snapshot's own set
    return projects.EVERYTHING in scope


def script_sessions(db: sqlite3.Connection, fresh: bool = True) -> set[str]:
    """The sessions a script ran, not a person: no message typed or picked, and at least one script
    prompt (claude -p, the SDK). Only allowed, unhidden events decide it (an excluded typed event
    never flips an allowed script prompt).
    """
    if fresh:
        authorize_events(db)
    rows = db.execute(
        "SELECT e.session FROM events e WHERE e.hidden = 0 AND e.cwd IN (SELECT cwd FROM "
        "allowed_folders) GROUP BY e.session "
        "HAVING SUM(e.who = 'you' AND e.how != 'script') = 0 AND SUM(e.how = 'script') > 0"
    )
    return {row["session"] for row in rows}


def script_projects(db: sqlite3.Connection) -> set[str]:
    """The projects whose every session was a script session, which no person worked in. Allowed,
    unhidden events only.
    """
    authorize_events(db)
    skip = script_sessions(db, fresh=False)
    if not skip:
        return set()
    sessions: dict[str, set[str]] = {}
    for row in db.execute(
        "SELECT DISTINCT e.project, e.session FROM events e WHERE e.hidden = 0 AND e.project != '' "
        "AND e.cwd IN (SELECT cwd FROM allowed_folders)"
    ):
        sessions.setdefault(row["project"], set()).add(row["session"])
    return {project for project, held in sessions.items() if held <= skip}


def turn_rows(db: sqlite3.Connection, ref: str) -> tuple[sqlite3.Row | None, list[sqlite3.Row]]:
    """A message and every typed, script or reply message of its turn in the same session, in the
    order they came. A note's ID names the message it was written in. Hidden and erased messages are
    not there.
    """
    row = db.execute(
        "SELECT * FROM events WHERE ref = ? AND text != '' ORDER BY session LIMIT 1", (ref,)
    ).fetchone()
    if row is None:
        row = db.execute(
            "SELECT e.* FROM notes n JOIN events e ON e.session = n.session AND e.ref = "
            "n.event_ref "
            "WHERE n.ref = ? AND e.text != '' ORDER BY e.session LIMIT 1",
            (ref,),
        ).fetchone()
    if row is None:
        return None, []
    from .forgotten_lines import without_forgotten

    turn = db.execute(
        "SELECT * FROM events WHERE session = ? AND turn = ? AND how IN ('typed', 'script', "
        "'reply') AND text != '' "
        "ORDER BY byte, id",
        (row["session"], row["turn"]),
    ).fetchall()
    return row, cast("list[sqlite3.Row]", without_forgotten(db, turn))

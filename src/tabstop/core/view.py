"""Work out what still stands: every surface reads this one computed picture, and nothing here
is stored."""

import difflib
import sqlite3
from datetime import datetime, timezone

from tabstop.core.projects import (
    base_name,
    ensure_allowed,
    event_in_scope,
    is_throwaway,
    snapshot_facts,
)
from tabstop.core.slim import replace
from tabstop.core.viewfindings import (
    stored_findings,
)
from tabstop.core.viewnotes import (
    RETIRED_TYPES,
    apply_references,
    associated_statuses,
    distinct_notes,
    file_notes,
    note_homes,
    note_key,
    replacement_versions,
    status_item,
    unnoted_turns,
    without_retired,
)
from tabstop.core.viewprojects import (
    display_names,
    project_table,
    shut_out,
)
from tabstop.core.viewtypes import (
    Finding,
    Status,
    View,
)
from tabstop.store.actions import record_action
from tabstop.store.scope import ignored_paths, scope_folders
from tabstop.store.states import ActionState, action_states


def _shared_folder_findings(colliding_projects: set[str]) -> list[Finding]:
    return [
        Finding(
            project,
            "colliding-project",
            f"{project} is shared by two folders, so it names neither",
        )
        for project in sorted(colliding_projects)
    ]


def _shared_ref_findings(rows, colliding_refs, destination) -> list[Finding]:
    findings = []
    for ref in sorted(colliding_refs & {row["ref"] for row in rows}):
        owner = next(destination[note_key(row)] for row in rows if row["ref"] == ref)
        findings.append(
            Finding(
                owner,
                "colliding-ref",
                f"{ref} belongs to two different notes, so it resolves to neither",
            )
        )
    return findings


def _authorized_refs(db, statuses: list[Status], colliding_refs: set[str]) -> frozenset:
    """The refs whose words a surface may use: unhidden, not colliding, not erased or unresolved."""
    unhidden = {
        row[0]
        for row in db.execute(
            "SELECT DISTINCT n.ref FROM note_rows n "
            "JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
            "WHERE e.hidden = 0"
        )
    }
    return frozenset(
        note.ref
        for note in statuses
        if note.ref not in colliding_refs
        and note.ref in unhidden
        and note.status not in ("erased", "unresolved")
    )


def view(db: sqlite3.Connection, now: datetime) -> View:  # noqa: ARG001 (every caller passes it)
    """Compute what every surface shows from notes, actions and age. Nothing is ever stored."""
    ignored, scope = ignored_paths(db), scope_folders(db)
    # Fresh for a build outside a snapshot; inside one, the snapshot's own set.
    allowed = ensure_allowed(db, scope)
    roots, colliding_projects = project_table(db, ignored, scope)
    shut = frozenset(
        row[0] for row in db.execute("SELECT DISTINCT project FROM project_paths")
    ) - frozenset(roots)
    names = display_names(roots)
    findings = _shared_folder_findings(colliding_projects)

    rows, colliding_refs, copies = distinct_notes(db, allowed)
    states = action_states(db)
    erased = {ref for ref, state in states.items() if state.erased}
    rows, destination, unresolved = file_notes(
        db, rows, roots, names, colliding_projects, findings, shut
    )
    findings += _shared_ref_findings(rows, colliding_refs, destination)
    replaced_by, closed = apply_references(
        rows,
        destination,
        unresolved,
        colliding_refs,
        states,
        erased,
        names,
        findings,
        homes=lambda row: note_homes(db, row, destination, roots, shut),
    )

    retired = frozenset(row["ref"] for row in rows if row["type"] in RETIRED_TYPES)
    statuses = [
        status_item(
            row,
            destination[note_key(row)],
            states,
            erased,
            unresolved,
            colliding_refs,
            replaced_by,
            closed,
            retired,
        )
        for row in rows
    ]
    statuses = [
        item
        for row, status in zip(rows, statuses)
        for item in associated_statuses(db, row, status, roots)
    ]
    authorized = _authorized_refs(db, statuses, colliding_refs)
    usable = {ref for ref in authorized if (states.get(ref) or ActionState()).visible}
    versions = replacement_versions({note.ref for note in statuses}, replaced_by, usable)
    statuses = [replace(note, version=versions[note.ref]) for note in statuses]

    findings += stored_findings(db, allowed)
    unnoted = unnoted_turns(db, statuses, copies)
    statuses, findings = without_retired(statuses, findings)
    return View(
        statuses,
        findings,
        names,
        roots,
        colliding_projects,
        unnoted,
        replaced_by,
        closed,
        states,
        authorized,
    )


def visible_roots(db: sqlite3.Connection, seen: View) -> dict[str, str]:
    """The projects a person may name: not ignored, not out of scope, not ambiguous."""
    ignored, scope = ignored_paths(db), scope_folders(db)
    facts = snapshot_facts(db)
    return {
        key: root
        for key, root in seen.roots.items()
        if not shut_out(root, ignored, scope, facts, db=db) and key not in seen.colliding_projects
    }


def did_you_mean(db: sqlite3.Connection, seen: View, text: str) -> str:
    """Name the closest project `resolve` could have found, or give "" when none is close."""
    names = [seen.names[key] for key in visible_roots(db, seen)]
    close = difflib.get_close_matches(text.lower(), names, n=1, cutoff=0.6)
    return f"Did you mean {close[0]}?" if close else ""


def resolve(db: sqlite3.Connection, seen: View, text: str) -> tuple[str, list[str]]:
    """Find the project a person named: its ID, its shown name, or a plain name only it holds.

    Returns the matches when many.
    """
    text = text.lower()
    if text in seen.colliding_projects:
        return "", []
    if text in seen.roots:
        hidden = shut_out(
            seen.roots[text], ignored_paths(db), scope_folders(db), snapshot_facts(db), db=db
        )
        return ("" if hidden else text), []
    visible = visible_roots(db, seen)
    exact = [key for key in visible if seen.names[key] == text]
    if exact:
        return exact[0], []
    found = [key for key, root in visible.items() if base_name(root) == text]
    if len(found) == 1:
        return found[0], []
    return "", sorted(seen.names[key] for key in found)


def snapshot_tables(db: sqlite3.Connection) -> set[str]:
    """Which of the snapshot's authorization tables this connection holds (`allowed_folders`,
    `allowed_init`).
    """
    return {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_temp_master WHERE name IN ('allowed_folders', 'allowed_init')"
        )
    }


def authorized_event(have: set[str]) -> str:
    """The SQL test an event `e` passes when the snapshot authorized it, given the snapshot's
    tables: its folder is in `allowed_folders`, or it is an init import its own note authorizes.
    """
    folders = "e.cwd IN (SELECT cwd FROM allowed_folders)" if "allowed_folders" in have else "0"
    init = (
        (
            "(e.cwd = '' AND e.ref LIKE 'init-%' AND EXISTS (SELECT 1 FROM note_rows n JOIN "
            "allowed_init a ON a.project = n.project AND a.named = n.named "
            "WHERE n.session = e.session AND n.event_ref = e.ref))"
        )
        if "allowed_init" in have
        else "0"
    )
    return f"({folders} OR {init})"


def newest_authorized(db: sqlite3.Connection, scope) -> dict[str, str]:
    """Each project's newest time over the events the SNAPSHOT authorized: folders in
    `allowed_folders`, and an init import its own note authorizes (`allowed_init`). A note counts
    for each project it is filed under, whichever project's session it was written in.

    Only a connection with neither table (a unit fixture) is judged per folder, the old way; one
    table alone is used as it is.
    """
    have = snapshot_tables(db)
    filed = "FROM note_projects p JOIN events e ON e.session = p.session AND e.ref = p.event_ref"
    newest: dict[str, str] = {}
    if have:
        for row in db.execute(
            f"SELECT e.project, MAX(e.at) AS last FROM events e WHERE e.project != '' AND "
            f"{authorized_event(have)} GROUP BY e.project UNION ALL "
            f"SELECT p.project, MAX(e.at) {filed} WHERE {authorized_event(have)} GROUP BY p.project"
        ):
            newest[row["project"]] = max(row["last"], newest.get(row["project"], ""))
        return newest
    admitted: dict[str, bool] = {}
    for row in db.execute(
        "SELECT project, cwd, MAX(at) AS last FROM events WHERE project != '' "
        "GROUP BY project, cwd UNION ALL "
        f"SELECT p.project, e.cwd, MAX(e.at) {filed} GROUP BY p.project, e.cwd"
    ):
        cwd = row["cwd"]
        if cwd not in admitted:
            admitted[cwd] = bool(cwd) and event_in_scope(cwd, scope, snapshot_facts(db), db=db)
        if admitted[cwd] and row["last"] > newest.get(row["project"], ""):
            newest[row["project"]] = row["last"]
    return newest


def active_projects(
    db: sqlite3.Connection, seen: View | None = None, temporary: bool = False
) -> list[str]:
    """List projects, most recent first, leaving out temporary folders (unless asked for).

    A project is listed when the snapshot authorized an event of it, or a note filed under it: the
    snapshot's verdict decides, so scope, ignores and the filesystem are not looked at again.
    """
    seen = seen or view(db, datetime.now(timezone.utc))
    newest = newest_authorized(db, scope_folders(db))
    rows = sorted(newest, key=lambda project: newest[project], reverse=True)
    return [
        project
        for project in rows
        if project in seen.roots and (temporary or not is_throwaway(seen.roots[project]))
    ]


def not_shut_out(db: sqlite3.Connection, seen: View) -> set[str]:
    """The projects of the snapshot with an event or a note the snapshot authorized (ignored and
    out-of-scope folders are not in it); no re-resolution.
    """
    return {
        project for project in newest_authorized(db, scope_folders(db)) if project in seen.roots
    }


def preview(
    db: sqlite3.Connection, ref: str, action: str, now: datetime
) -> list[tuple[Status, str]]:
    """Show what forget or unforget would change, without changing anything.

    The action is tried inside a savepoint, the view is recomputed at the same moment, and the
    savepoint is rolled back.

    Returns each note whose status would change, with its new status.
    """
    before = {note.ref: note for note in view(db, now).statuses}
    db.execute("SAVEPOINT preview")
    try:
        record_action(db, ref, action, now)
        after = {note.ref: note.status for note in view(db, now).statuses}
    finally:
        db.execute("ROLLBACK TO preview")
        db.execute("RELEASE preview")
    return [
        (note, after[key])
        for key, note in sorted(before.items())
        if key in after and after[key] != note.status
    ]

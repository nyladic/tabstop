"""Work out what still stands: every surface reads this one computed picture, and nothing here is stored."""

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from tabstop_legacy.ingest import codex
from tabstop_legacy.store.db import ActionState, action_states, ignored_paths, note_identity, record_action, scope_folders
from tabstop_legacy.core.projects import base_name, in_scope, is_ignored, register_scope, is_throwaway

WORK_NOTES = ("state", "done", "decided")
REPLY_WARNINGS = ("not-at-end", "bad-line")


@dataclass(frozen=True)
class Status:
    """A note plus what computing its status found."""

    ref: str
    project: str
    type: str
    text: str
    target: str
    session: str
    at: str
    status: str
    turn: int = 0
    seq: int = field(default=0, compare=False)
    version: int = field(default=1, compare=False)  # 1 + the earlier notes it replaced, followed through accepted replacements
    done_at: str = field(default="", compare=False)  # when the person closed it, while that stands


@dataclass(frozen=True)
class Finding:
    """Something a reader must see: a problem found while reading or while computing status."""

    project: str
    kind: str
    detail: str
    refs: tuple[str, ...] = ()
    at: str = ""  # Only a warning about one past reply has this, and only that kind ages out.


@dataclass(frozen=True)
class View:
    """What every surface reads: one computed picture, keyed by note ID and project ID. Nothing here is stored."""

    statuses: list[Status]
    findings: list[Finding]
    names: dict[str, str]
    roots: dict[str, str]
    colliding_projects: set[str]
    unnoted: list[tuple[str, int, str, str]]
    replaced_by: dict[str, list[str]] = field(default_factory=dict)  # target -> the notes whose was: the resolver accepted
    closed_by: dict[str, list[str]] = field(default_factory=dict)  # open item -> the done: or decided: notes the resolver accepted
    states: dict[str, ActionState] = field(default_factory=dict)
    authorized: frozenset = frozenset()  # notes whose words a history, review or model message may use


def parse_time(value: str) -> datetime | None:
    """Read a transcript timestamp, whose Z Python cannot read before 3.11. A missing one means the age is unknown."""
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def project_table(db: sqlite3.Connection) -> tuple[dict[str, str], set[str]]:
    """Return each project's root, and the IDs two different roots ended up sharing."""
    roots: dict[str, str] = {}
    colliding: set[str] = set()
    for row in db.execute("SELECT path, project FROM project_paths ORDER BY path"):
        if row["project"] in roots:
            colliding.add(row["project"])
        else:
            roots[row["project"]] = row["path"]
    return roots, colliding


def shut_out(root: str, ignored: list[str], scope: list[str]) -> bool:
    """Say whether a project must not show: the user ignored its folder, or never turned Tabstop on for it. Nothing is deleted either way."""
    return is_ignored(root, ignored) or not in_scope(root, scope)


def display_names(roots: dict[str, str]) -> dict[str, str]:
    """Name projects by folder, adding parents only where two would read the same. A throwaway repo never lengthens a real name."""
    real = {key: root for key, root in roots.items() if not is_throwaway(root)}
    names = unique_names(roots)
    names.update(unique_names(real))
    return names


def unique_names(roots: dict[str, str]) -> dict[str, str]:
    """Give each root the shortest ending of its path that no other root shares."""
    parts = {project: Path(root).parts for project, root in roots.items()}
    deepest = max((len(p) for p in parts.values()), default=0)
    endings = Counter((depth, ending(path, depth)) for path in parts.values() for depth in range(1, deepest + 1))
    names = {}
    for project, path in parts.items():
        for depth in range(1, len(path) + 1):
            name = ending(path, depth) or roots[project]
            if endings[depth, ending(path, depth)] == 1:
                break
        names[project] = name
    return names


def ending(parts: tuple[str, ...], depth: int) -> str:
    """Return a path's last parts as a lower-case name."""
    return "/".join(parts[-depth:]).lower().lstrip("/")


def resolve_named(named: str, writer: str, at: str, roots: dict[str, str], names: dict[str, str], first: dict[str, str],
                  colliding: set[str]) -> tuple[str, str]:
    """Find which project tabstop[x] meant, from records alone. Returns the ID, or empty and the kind of problem."""
    named = named.lower()
    if named in colliding:
        return "", "colliding-project"
    if named in roots:
        return named, ""
    if writer in roots and named in (base_name(roots[writer]), names[writer]):
        return writer, ""
    found = [key for key, root in roots.items() if named in (base_name(root), names[key])]
    timely = [key for key in found if first.get(key, "\uffff") <= at]
    choice = timely or found
    if len(choice) == 1:
        return choice[0], ""
    return "", "ambiguous-project" if choice else "unknown-project"


def distinct_notes(db: sqlite3.Connection) -> tuple[list[sqlite3.Row], set[str]]:
    """Count identical copies of a note once, and name the IDs that two different records share. A note counts only when the message
    it was written in ran in a chosen project (that message's own folder, not the project the note is addressed to); this is decided
    before anything else, so a note from a project turned off can neither show, replace, close nor collide with one that may."""
    register_scope(db)
    copies: dict[str, dict[tuple, sqlite3.Row]] = {}
    for row in db.execute("WITH allowed AS (SELECT n.*, e.cwd AS source_cwd FROM notes n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
                          "WHERE tabstop_in_scope(e.cwd) OR (e.cwd = '' AND e.ref LIKE 'init-%' AND tabstop_project_in_scope(n.project, n.named))) SELECT *, MIN(seq) OVER (PARTITION BY ref) AS first_seq FROM allowed ORDER BY session"):
        copies.setdefault(row["ref"], {}).setdefault(note_identity(row), row)
    rows = sorted((row for group in copies.values() for row in group.values()), key=lambda row: (row["at"], row["ref"], row["session"]))
    return rows, {ref for ref, group in copies.items() if len(group) > 1}


def note_key(row: sqlite3.Row) -> tuple[str, str, int]:
    """Identify one stored note row, which an ID alone cannot do when IDs collide."""
    return row["session"], row["event_ref"], row["position"]


def file_notes(db: sqlite3.Connection, rows: list[sqlite3.Row], roots: dict[str, str], names: dict[str, str], colliding: set[str],
               findings: list[Finding]) -> tuple[list[sqlite3.Row], dict[tuple, str], set[tuple]]:
    """Decide each note's project, dropping notes aimed at ignored projects. Returns the notes kept, their projects and those unresolved."""
    ignored, scope = ignored_paths(db), scope_folders(db)
    first = {row["project"]: row["first"] for row in db.execute("SELECT project, MIN(at) AS first FROM event_rows GROUP BY project")}
    destination: dict[tuple[str, str, int], str] = {}
    unresolved: set[tuple[str, str, int]] = set()
    kept = []
    for row in rows:
        key = note_key(row)
        project = row["project"]
        if row["named"]:
            found, problem = resolve_named(row["named"], project, row["at"], roots, names, first, colliding)
            if problem:
                unresolved.add(key)
                findings.append(Finding(project, problem, f"{row['ref']} names {row['named']}, which is not one known project"))
            else:
                project = found
        if project in roots and shut_out(roots[project], ignored, scope):
            continue
        destination[key] = project
        kept.append(row)
    return kept, destination, unresolved


def apply_references(rows: list[sqlite3.Row], destination: dict[tuple, str], unresolved: set[tuple], colliding_refs: set[str],
                     states: dict[str, ActionState], erased: set[str], names: dict[str, str],
                     findings: list[Finding]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Follow every was: and done:. A reference that cannot count has no effect and becomes a finding."""
    by_ref = {row["ref"]: row for row in rows if row["ref"] not in colliding_refs}
    replaced_by: dict[str, list[str]] = {}
    closed: dict[str, list[str]] = {}
    for row in rows:
        ref = row["ref"]
        forgotten = ref not in colliding_refs and not (states.get(ref) or ActionState()).visible
        if forgotten or ref in erased or row["event_ref"] in erased or note_key(row) in unresolved or ref in colliding_refs:
            continue
        target_ref = row["target"]
        if not target_ref:
            continue
        project = destination[note_key(row)]
        target = by_ref.get(target_ref)
        if target_ref in colliding_refs:
            findings.append(Finding(project, "colliding-ref", f"{ref} points at {target_ref}, which belongs to two different notes, so it has no effect", (ref,)))
        elif target is None:
            findings.append(Finding(project, "unknown-target", f"{ref} points at {target_ref[:60]}, not a known note", (ref,)))
        elif destination[note_key(target)] != project:
            findings.append(Finding(project, "wrong-project", f"{ref} points at {target_ref} in {names.get(destination[note_key(target)], 'another project')}", (ref,)))
        elif row["type"] in ("done", "decided") and target["type"] == "open":
            closed.setdefault(target_ref, []).append(ref)
        elif row["type"] == target["type"] and row["type"] != "done":
            replaced_by.setdefault(target_ref, []).append(ref)
        else:
            findings.append(Finding(project, "wrong-type", f"{row['type']} {ref} cannot close {target['type']} {target_ref}", (ref,)))
    for target_ref, replacers in replaced_by.items():
        if len(replacers) > 1:
            findings.append(Finding(destination[note_key(by_ref[target_ref])], "conflict",
                                    f"{', '.join(replacers)} all replace {target_ref}: neither wins", tuple(replacers)))
    return replaced_by, closed


def note_status(row: sqlite3.Row, state: ActionState | None, erased: set[str], unresolved: set[tuple], replaced: bool, closed: bool, now: datetime) -> str:
    """Name what has happened to one note. A note stands until it is replaced, closed (by a later note or by the person), forgotten or erased."""
    state = state or ActionState()
    if state.erased or row["event_ref"] in erased:
        return "erased"
    if not state.visible:
        return "forgotten"
    if note_key(row) in unresolved:
        return "unresolved"
    if replaced:
        return "replaced"
    if closed or state.person_done:
        return "done"
    return "standing"


def replacement_versions(refs: set[str], replaced_by: dict[str, list[str]], usable: set[str]) -> dict[str, int]:
    """Count each note's version: 1 plus the distinct notes found by following accepted replacements backwards. The walk starts with the
    note already visited, stops at a note it has met (a cycle ends there) and never enters one that may not count (forgotten, erased,
    unauthorized, colliding): a forgotten middle note cuts the chain."""
    replaces: dict[str, list[str]] = {}
    for target, replacers in replaced_by.items():
        for replacer in replacers:
            replaces.setdefault(replacer, []).append(target)
    versions = {}
    for ref in refs:
        visited, queue = {ref}, [ref]
        while queue:
            for earlier in replaces.get(queue.pop(), []):
                if earlier not in visited and earlier in usable:
                    visited.add(earlier)
                    queue.append(earlier)
        versions[ref] = len(visited)
    return versions


def unnoted_turns(db: sqlite3.Connection, statuses: list[Status]) -> list[tuple[str, int, str, str]]:
    """Find turns that changed files in a project and left no note resolved to that project."""
    noted = {(n.session, n.turn, n.project) for n in statuses if n.type in WORK_NOTES and n.status != "unresolved"}
    register_scope(db)
    return [(r["session"], r["turn"], r["project"], r["last"]) for r in db.execute(
        "SELECT session, turn, project, MAX(at) AS last FROM work WHERE hidden = 0 AND tabstop_in_scope(cwd) GROUP BY session, turn, project")
        if (r["session"], r["turn"], r["project"]) not in noted]


def stored_findings(db: sqlite3.Connection) -> list[Finding]:
    """Collect what reading found, and what can only be seen by comparing records now."""
    findings = []
    # A problem about a whole transcript has no event: its project is the one its source was read for.
    for row in db.execute("SELECT p.*, COALESCE(e.project, (SELECT s.project FROM sources s WHERE s.session = p.session AND s.project != '' "
                          "ORDER BY s.read_at DESC LIMIT 1)) AS project FROM problems p LEFT JOIN events e "
                          "ON e.session = p.session AND e.ref = p.event_ref AND p.event_ref != '' "
                          "WHERE p.event_ref = '' OR e.id IS NOT NULL ORDER BY p.at, p.detail"):
        if row["project"] is None:
            continue
        findings.append(Finding(row["project"], row["kind"], row["detail"], at=row["at"] if row["kind"] in REPLY_WARNINGS else ""))
    for row in db.execute("SELECT ref, MIN(project) AS project FROM events WHERE text != '' AND ref IN "
                          "(SELECT ref FROM event_rows GROUP BY ref HAVING COUNT(*) > 1) GROUP BY ref HAVING COUNT(DISTINCT text) > 1 ORDER BY ref"):
        findings.append(Finding(row["project"], "changed-text", f"{row['ref']} has different text in two sessions"))
    for row in db.execute("SELECT n.ref, n.project FROM note_rows n LEFT JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
                          "WHERE e.id IS NULL ORDER BY n.ref"):
        findings.append(Finding(row["project"], "lost-event", f"{row['ref']} has lost the message it came from"))
    for row in db.execute("SELECT project, path, session, error FROM sources WHERE error != '' ORDER BY path"):
        if row["session"].startswith("codex:"):  # a Codex rollout's file name says nothing; its session ID does
            if codex.outcome(row["error"], False, 0, 0) in ("unsupported", "unreadable"):  # only these count as could not be read
                findings.append(Finding(row["project"], "unreadable", f"Codex session {row['session'].rsplit(':', 1)[1][:8]}: {row['error'].split(': ', 1)[-1]}"))
        else:
            findings.append(Finding(row["project"], "unreadable", f"{Path(row['path']).name[:13]}: {row['error']}"))
    return findings


def view(db: sqlite3.Connection, now: datetime) -> View:
    """Compute what every surface shows from notes, actions and age. Nothing here is ever stored."""
    roots, colliding_projects = project_table(db)
    names = display_names(roots)
    findings: list[Finding] = []
    for project in sorted(colliding_projects):
        findings.append(Finding(project, "colliding-project", f"{project} is shared by two folders, so it names neither"))

    rows, colliding_refs = distinct_notes(db)
    states = action_states(db)
    erased = {ref for ref, state in states.items() if state.erased}
    rows, destination, unresolved = file_notes(db, rows, roots, names, colliding_projects, findings)
    for ref in sorted(colliding_refs & {row["ref"] for row in rows}):
        owner = next(destination[note_key(row)] for row in rows if row["ref"] == ref)
        findings.append(Finding(owner, "colliding-ref", f"{ref} belongs to two different notes, so it resolves to neither"))
    replaced_by, closed = apply_references(rows, destination, unresolved, colliding_refs, states, erased, names, findings)

    statuses = []
    for row in rows:
        ref = row["ref"]
        state = None if ref in colliding_refs and not (states.get(ref) or ActionState()).erased else states.get(ref)
        status = note_status(row, state, erased, unresolved, ref in replaced_by and ref not in colliding_refs,
                             ref in closed and ref not in colliding_refs, now)
        by_you = status == "done" and state is not None and state.person_done
        done_at = next((at for _, at, action in reversed(state.events) if action == "done"), "") if by_you else ""
        statuses.append(Status(ref, destination[note_key(row)], row["type"], row["text"], row["target"], row["session"], row["at"], status, row["turn"], row["first_seq"],
                               done_at=done_at))
    unhidden = {row[0] for row in db.execute("SELECT DISTINCT n.ref FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
                                             "WHERE e.hidden = 0")}
    authorized = frozenset(note.ref for note in statuses if note.ref not in colliding_refs and note.ref in unhidden
                           and note.status not in ("erased", "unresolved"))
    usable = {ref for ref in authorized if (states.get(ref) or ActionState()).visible}
    versions = replacement_versions({note.ref for note in statuses}, replaced_by, usable)
    statuses = [replace(note, version=versions[note.ref]) for note in statuses]

    findings += stored_findings(db)
    return View(statuses, findings, names, roots, colliding_projects, unnoted_turns(db, statuses), replaced_by, closed, states, authorized)


def resolve(db: sqlite3.Connection, seen: View, text: str) -> tuple[str, list[str]]:
    """Find the project a person named: its ID, its shown name, or a plain name only it holds. Returns the matches when many."""
    text = text.lower()
    if text in seen.colliding_projects:
        return "", []
    if text in seen.roots:
        hidden = shut_out(seen.roots[text], ignored_paths(db), scope_folders(db))
        return ("" if hidden else text), []
    ignored, scope = ignored_paths(db), scope_folders(db)
    visible = {key: root for key, root in seen.roots.items() if not shut_out(root, ignored, scope) and key not in seen.colliding_projects}
    exact = [key for key in visible if seen.names[key] == text]
    if exact:
        return exact[0], []
    found = [key for key, root in visible.items() if base_name(root) == text]
    if len(found) == 1:
        return found[0], []
    return "", sorted(seen.names[key] for key in found)


def active_projects(db: sqlite3.Connection, seen: View | None = None, temporary: bool = False) -> list[str]:
    """List projects, most recent first, leaving out temporary folders (unless asked for) and what the user shut out."""
    seen = seen or view(db, datetime.now(timezone.utc))
    ignored, scope = ignored_paths(db), scope_folders(db)
    rows = db.execute("SELECT project FROM events WHERE project != '' GROUP BY project ORDER BY MAX(at) DESC")
    return [row["project"] for row in rows if row["project"] in seen.roots and not shut_out(seen.roots[row["project"]], ignored, scope) and (temporary or not is_throwaway(seen.roots[row["project"]]))]


def preview(db: sqlite3.Connection, ref: str, action: str, now: datetime) -> list[tuple[Status, str]]:
    """Show what forget or unforget would change, without changing anything: the action is tried inside a savepoint,
    the view is recomputed at the same moment, and the savepoint is rolled back. Returns each note whose status would change,
    with its new status."""
    before = {note.ref: note for note in view(db, now).statuses}
    db.execute("SAVEPOINT preview")
    try:
        record_action(db, ref, action, now)
        after = {note.ref: note.status for note in view(db, now).statuses}
    finally:
        db.execute("ROLLBACK TO preview")
        db.execute("RELEASE preview")
    return [(note, after[key]) for key, note in sorted(before.items()) if key in after and after[key] != note.status]

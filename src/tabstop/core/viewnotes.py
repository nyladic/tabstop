"""File each note under a project, follow its was: and done: references and name its status."""

import bisect
import sqlite3

from tabstop.core.notes import NOTE_ID, REF_HEX
from tabstop.core.projects import ensure_allowed, ensure_init
from tabstop.core.viewprojects import first_seen, resolve_named
from tabstop.core.viewtypes import WORK_NOTES, Finding, Status, finding_refs
from tabstop.store.attribution import associations
from tabstop.store.scope import scope_folders
from tabstop.store.states import ActionState, note_identity


def distinct_notes(
    db: sqlite3.Connection, allowed: frozenset | None = None
) -> tuple[list[sqlite3.Row], set[str], dict[tuple, list[tuple[str, int]]]]:
    """Count identical copies of a note once, and name the IDs that two different records share.

    A note counts only when the message it was written in ran in a chosen project (that message's
    own folder, not the project the note is addressed to); this is decided before anything else, so
    a note from a project turned off can neither show, replace, close nor collide with one that may.
    The third value lists, for each kept note, the (session, turn) of every authorized copy of it.
    """
    scope = scope_folders(db)
    allowed = ensure_allowed(db, scope) if allowed is None else allowed
    ensure_init(db, scope, allowed)
    copies: dict[str, dict[tuple, sqlite3.Row]] = {}
    where: dict[tuple, list[tuple[str, int]]] = {}
    for row in db.execute(
        "WITH allowed AS (SELECT n.*, e.cwd AS source_cwd FROM notes n JOIN event_rows e ON "
        "e.session = n.session AND e.ref = n.event_ref "
        "WHERE e.cwd IN (SELECT cwd FROM allowed_folders) OR (e.cwd = '' AND e.ref LIKE 'init-%' "
        "AND EXISTS "
        "(SELECT 1 FROM allowed_init a WHERE a.project = n.project AND a.named = n.named))) "
        "SELECT *, MIN(seq) OVER (PARTITION BY ref) AS first_seq FROM allowed ORDER BY session"
    ):
        copies.setdefault(row["ref"], {}).setdefault(note_identity(row), row)
        where.setdefault((row["ref"], note_identity(row)), []).append((row["session"], row["turn"]))
    rows = sorted(
        (row for group in copies.values() for row in group.values()),
        key=lambda row: (row["at"], row["position"], row["ref"], row["session"]),
    )
    return (
        rows,
        {ref for ref, group in copies.items() if len(group) > 1},
        {
            (row["ref"], row["session"], row["turn"]): where[(row["ref"], note_identity(row))]
            for row in rows
        },
    )


def note_key(row: sqlite3.Row | dict) -> tuple[str, str, int]:
    """Identify one stored note row, which an ID alone cannot do when IDs collide."""
    return row["session"], row["event_ref"], row["position"]


def file_notes(
    db: sqlite3.Connection,
    rows: list[sqlite3.Row],
    roots: dict[str, str],
    names: dict[str, str],
    colliding: set[str],
    findings: list[Finding],
    shut: frozenset = frozenset(),
    first: dict[str, str] | None = None,
) -> tuple[list[sqlite3.Row], dict[tuple, str], set[tuple]]:
    """Decide each note's project, dropping notes aimed at ignored projects.

    Returns the notes kept, their projects and those unresolved. A project's first-seen time (a
    routing input) comes from authorized, unhidden events only; a caller that already has it passes
    it.
    """
    if first is None:
        first = first_seen(db)
    destination: dict[tuple[str, str, int], str] = {}
    unresolved: set[tuple[str, str, int]] = set()
    kept = []
    for row in rows:
        key = note_key(row)
        project = row["project"]
        state, projects, _ = associations(db, key)
        if state and state != "legacy":
            visible = [p for p, _ in projects if p in roots and p not in shut]
            if state != "resolved" or not visible:
                continue
            destination[key] = visible[0]
            kept.append(row)
            continue
        if row["named"]:
            found, problem = resolve_named(
                row["named"], project, row["at"], roots, names, first, colliding
            )
            if problem:
                unresolved.add(key)
                findings.append(
                    Finding(
                        project,
                        problem,
                        f"{row['ref']} names {row['named']}, which is not one known project",
                    )
                )
            else:
                project = found
        if project in shut:
            continue
        destination[key] = project
        kept.append(row)
    return kept, destination, unresolved


def _reference_counts(row, states, erased, unresolved, colliding_refs) -> bool:
    """Whether a note's own was: or done: may count: not forgotten, erased, unresolved or shared."""
    ref = row["ref"]
    forgotten = ref not in colliding_refs and not (states.get(ref) or ActionState()).visible
    return not (
        forgotten
        or ref in erased
        or row["event_ref"] in erased
        or note_key(row) in unresolved
        or ref in colliding_refs
    )


def note_homes(db, row, destination, roots, shut) -> frozenset:
    """Every project that may show a note now. A note with no attribution of its own, or an older
    one, has only the project it was filed under."""
    key = note_key(row)
    state, projects, _ = associations(db, key)
    if not state or state == "legacy":
        return frozenset((destination[key],))
    return frozenset(p for p, _ in projects if p in roots and p not in shut)


def _reference_problem(
    row, project, target, destination, names, colliding_refs, homes=None
) -> Finding | None:
    """The finding for a reference that points nowhere it may, or None when the target is usable."""
    ref, target_ref = row["ref"], row["target"]
    if target_ref in colliding_refs:
        return Finding(
            project,
            "colliding-ref",
            f"{ref} points at {target_ref}, which belongs to two different notes, "
            "so it has no effect",
            (ref,),
        )
    if target is None:
        return Finding(
            project,
            "unknown-target",
            f"{ref} points at {target_ref}, not a known note",
            (ref,),
        )
    if homes is not None:
        apart = not (homes(row) & homes(target))
    else:
        apart = destination[note_key(target)] != project
    if apart:
        where = names.get(destination[note_key(target)], "another project")
        verb = "close" if row["type"] == "done" else "replace"
        said = (
            f"A note from this project ({ref}) tried to {verb} a note in {where} ({target_ref}). "
            f"A project's notes can only {verb} its own."
        )
        return Finding(project, "wrong-project", said, (ref,))
    return None


NOTE_NOUNS = {
    "state": "a stopped note",
    "decided": "a decision",
    "open": "an older note",
    "rule": "a rule",
    "done": "an older note",
}


def _wrong_type(row, target) -> str:
    """Say plainly why a note's was: cannot count against the note it names."""
    ref, target_ref = row["ref"], row["target"]
    noun, aimed = NOTE_NOUNS[row["type"]], NOTE_NOUNS[target["type"]]
    return (
        f"{noun.capitalize()} ({ref}) tried to replace {aimed} ({target_ref}). "
        "A note can only replace its own type."
    )


def _short_names(rows, edges, by_ref, colliding_refs) -> dict[str, set[str]]:
    """The notes each short target (an ID made before schema 16, a prefix of the wide ID) starts."""
    wanted = {
        row["target"]
        for row in (rows if edges is None else edges)
        if row["target"] not in by_ref
        and row["target"] not in colliding_refs
        and NOTE_ID.fullmatch(row["target"])
        and len(row["target"]) < 1 + REF_HEX
    }
    if not wanted:
        return {}
    known = sorted({row["ref"] for row in rows})
    found: dict[str, set[str]] = {}
    for short in wanted:
        low = bisect.bisect_left(known, short)
        matches = set()
        for ref in known[low:]:
            if not ref.startswith(short):
                break
            matches.add(ref)
        if matches:
            found[short] = matches
    return found


def apply_references(
    rows: list,
    destination: dict[tuple, str],
    unresolved: set[tuple],
    colliding_refs: set[str],
    states: dict[str, ActionState],
    erased: set[str],
    names: dict[str, str],
    findings: list[Finding],
    edges: list[sqlite3.Row] | None = None,
    homes=None,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Follow every was: and done:.

    A reference that cannot count has no effect and becomes a finding. `rows` is what a reference
    can be resolved against; `edges` (default: all of them) are the rows whose own references are
    followed. `homes(row)` gives every project a note shows in: a reference counts when the two
    notes share one, and then it counts in all of them.
    """
    by_ref = {row["ref"]: row for row in rows if row["ref"] not in colliding_refs}
    colliding_refs = set(colliding_refs)
    named_by = _short_names(rows, edges, by_ref, colliding_refs)
    retired_refs = {row["ref"] for row in rows if row["type"] in RETIRED_TYPES}
    replaced_by: dict[str, list[str]] = {}
    closed: dict[str, list[str]] = {}
    for row in rows if edges is None else edges:
        target_ref = row["target"]
        if target_ref in named_by:  # an ID made before schema 16 names the notes it starts
            found = named_by[target_ref]
            if len(found) == 1:
                target_ref = next(iter(found))
            else:
                colliding_refs.add(target_ref)  # two notes start with it: it names neither
        if not target_ref or not _reference_counts(row, states, erased, unresolved, colliding_refs):
            continue
        ref, project = row["ref"], destination[note_key(row)]
        if target_ref in retired_refs:
            continue  # a note aimed at a retired one has no effect and says nothing about it
        target = by_ref.get(target_ref)
        problem = _reference_problem(
            row, project, target, destination, names, colliding_refs, homes
        )
        if problem:
            findings.append(problem)
        elif target is not None and row["type"] in ("done", "decided") and target["type"] == "open":
            closed.setdefault(target_ref, []).append(ref)
        elif target is not None and row["type"] == target["type"] and row["type"] != "done":
            replaced_by.setdefault(target_ref, []).append(ref)
        else:
            findings.append(Finding(project, "wrong-type", _wrong_type(row, target), (ref,)))
    for target_ref, replacers in replaced_by.items():
        if len(replacers) > 1:
            findings.append(
                Finding(
                    destination[note_key(by_ref[target_ref])],
                    "conflict",
                    f"{', '.join(replacers)} all replace {target_ref}, so neither wins",
                    tuple(replacers),
                )
            )
    return replaced_by, closed


def note_status(
    row: sqlite3.Row | dict,
    state: ActionState | None,
    erased: set[str],
    unresolved: set[tuple],
    replaced: bool,
    closed: bool,
) -> str:
    """Name what has happened to one note.

    A note stands until it is replaced, closed (by a later note or by the person), forgotten or
    erased.
    """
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


def replacement_versions(
    refs: set[str], replaced_by: dict[str, list[str]], usable: set[str]
) -> dict[str, int]:
    """Count each note's version: 1 plus the distinct notes found by following accepted replacements
    backwards.

    The walk starts with the note already visited, stops at a note it has met (a cycle ends there)
    and never enters one that may not count (forgotten, erased, unauthorized, colliding): a
    forgotten middle note cuts the chain.
    """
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


def unnoted_turns(
    db: sqlite3.Connection,
    statuses: list[Status],
    copies: dict[tuple, list[tuple[str, int]]] | None = None,
) -> list[tuple[str, int, str, str]]:
    """Find turns that changed files in a project and left no note resolved to that project.

    A session's work is covered by that session's own authorized copy of the note, even when another
    session's copy won the display deduplication.
    """
    copies = copies or {}
    noted = set()
    for n in statuses:
        if n.type in WORK_NOTES and n.status != "unresolved":
            noted.add((n.session, n.turn, n.project))
            noted.update(
                (session, turn, n.project)
                for session, turn in copies.get((n.ref, n.session, n.turn), ())
            )
    return [
        (r["session"], r["turn"], r["project"], r["last"])
        for r in db.execute(
            "SELECT session, turn, project, MAX(at) AS last FROM work WHERE hidden = 0 AND cwd IN "
            "(SELECT cwd FROM allowed_folders) GROUP BY session, turn, project"
        )
        if (r["session"], r["turn"], r["project"]) not in noted
    ]


def status_item(
    row: sqlite3.Row | dict,
    project: str,
    states: dict,
    erased: set,
    unresolved: set,
    colliding_refs: set,
    replaced_by: dict,
    closed: dict,
    retired: frozenset = frozenset(),
) -> Status:
    """Work out one note's status from its actions and age. A target that is a retired note is
    never named, since no surface lists those."""
    ref = row["ref"]
    state = (
        None
        if ref in colliding_refs and not (states.get(ref) or ActionState()).erased
        else states.get(ref)
    )
    status = note_status(
        row,
        state,
        erased,
        unresolved,
        ref in replaced_by and ref not in colliding_refs,
        ref in closed and ref not in colliding_refs,
    )
    return Status(
        ref,
        project,
        row["type"],
        row["text"],
        "" if row["target"] in retired else row["target"],
        row["session"],
        row["at"],
        status,
        row["turn"],
        row["first_seq"],
    )


# Notes of these types are still read, stored and resolved, so an old store opens as it was, but no
# surface lists them: Tabstop reports where work stopped, never a list of what is left.
RETIRED_TYPES = ("open", "done")


def without_retired(statuses: list, findings: list) -> tuple[list, list]:
    """The notes and findings a surface may use: none of a retired type, and no finding
    about one."""
    gone = {note.ref for note in statuses if note.type in RETIRED_TYPES}
    if not gone:
        return statuses, findings
    kept = [note for note in statuses if note.ref not in gone]

    def about_retired(finding) -> bool:
        if set(finding_refs(finding)) & gone:
            return True
        # a shared ID names no ref of its own, its detail starts with the ID
        return finding.kind == "colliding-ref" and finding.detail.split(" ", 1)[0] in gone

    return kept, [f for f in findings if not about_retired(f)]


def associated_statuses(db: sqlite3.Connection, row, item: Status, roots: dict) -> list[Status]:
    """Project views share the same status and ID while reading retained associations."""
    from tabstop.core.slim import replace

    state, projects, cross = associations(db, note_key(row))
    if not state or state == "legacy":
        return [replace(item, labels=("legacy",))]
    return [
        replace(
            item,
            project=project,
            labels=tuple(
                label
                for label in (
                    "cross-project" if cross else "",
                    "fallback" if provenance == "start_folder" else "",
                )
                if label
            ),
        )
        for project, provenance in projects
        if project in roots
    ]

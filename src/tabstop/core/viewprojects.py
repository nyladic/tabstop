"""Project tables: which folders make a project, what each is called, and when it was first seen."""

import sqlite3
from collections import Counter
from pathlib import Path

from tabstop.core import textclean
from tabstop.core.projects import base_name, in_scope, is_ignored, is_throwaway, snapshot_facts
from tabstop.store.scope import ignored_paths, scope_folders


def project_table(
    db: sqlite3.Connection, ignored: list[str] | None = None, scope: list[str] | None = None
) -> tuple[dict[str, str], set[str]]:
    """Return each authorized project's root, and the IDs two different authorized roots ended up
    sharing.

    Only a path that is not shut out (ignored, or outside the scope) contributes: an excluded path
    can neither lend its name, nor become a project's root, nor make a collision with one that
    shows.
    """
    roots, colliding, _ = project_table_all(db, ignored, scope)
    return roots, colliding


def project_table_all(
    db: sqlite3.Connection,
    ignored: list[str] | None = None,
    scope: list[str] | None = None,
    facts=None,
) -> tuple[dict[str, str], set[str], frozenset]:
    """`project_table` and, from the same read of project_paths, the projects fully shut out.

    A project is shut out when every one of its paths is.
    """
    ignored = ignored_paths(db) if ignored is None else ignored
    scope = scope_folders(db) if scope is None else scope
    facts = (
        snapshot_facts(db) if facts is None else facts
    )  # inside a snapshot a root is judged with the snapshot's own filesystem facts
    roots: dict[str, str] = {}
    colliding: set[str] = set()
    every: set[str] = set()
    for row in db.execute("SELECT path, project FROM project_paths ORDER BY path"):
        every.add(row["project"])
        if shut_out(row["path"], ignored, scope, facts, db=db):
            continue
        if row["project"] in roots:
            colliding.add(row["project"])
        else:
            roots[row["project"]] = row["path"]
    return roots, colliding, frozenset(every) - frozenset(roots)


def shut_out(root: str, ignored: list[str], scope: list[str], facts=None, db=None) -> bool:
    """Say whether a project must not show.

    Either the user ignored its folder, or never turned Tabstop on for it.

    Nothing is deleted either way.
    """
    return is_ignored(root, ignored) or not in_scope(root, scope, facts, db=db)


def display_names(roots: dict[str, str]) -> dict[str, str]:
    """Name projects by folder, adding parents only where two would read the same.

    A throwaway repo never lengthens a real name.
    """
    real = {key: root for key, root in roots.items() if not is_throwaway(root)}
    names = unique_names(roots)
    names.update(unique_names(real))
    return names


def unique_names(roots: dict[str, str]) -> dict[str, str]:
    """Give each root the shortest ending of its path that no other root shares."""
    parts = {project: Path(textclean.home(root)).parts for project, root in roots.items()}
    deepest = max((len(p) for p in parts.values()), default=0)
    endings = Counter(
        (depth, ending(path, depth)) for path in parts.values() for depth in range(1, deepest + 1)
    )
    names = {}
    for project, path in parts.items():
        for depth in range(1, len(path) + 1):
            name = ending(path, depth) or textclean.home(roots[project])
            if endings[depth, ending(path, depth)] == 1:
                break
        else:  # the same path under two accounts: the project's own ID tells them apart
            name = f"{name} #{project[:8]}"
        names[project] = name
    return names


def ending(parts: tuple[str, ...], depth: int) -> str:
    """Return a path's last parts as a lower-case name."""
    return "/".join(parts[-depth:]).lower().lstrip("/")


def resolve_named(
    named: str,
    writer: str,
    at: str,
    roots: dict[str, str],
    names: dict[str, str],
    first: dict[str, str],
    colliding: set[str],
) -> tuple[str, str]:
    """Find which project tabstop[x] meant, from records alone.

    Returns the ID, or empty and the kind of problem.
    """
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


def allowed_pairs(db: sqlite3.Connection, allowed=None):
    """Yield each (project, folder) pair that has unhidden events in an allowed folder.

    Found by a loop of single-column seeks on the partial index `events_first_seen`: one seek per
    pair of the store, never a walk of a pair's events.

    `allowed` is a set of folders, or None for the loaded TEMP TABLE allowed_folders.
    """
    if allowed is None:
        allowed = {row[0] for row in db.execute("SELECT cwd FROM allowed_folders")}
    idx = "INDEXED BY events_first_seen"
    project = db.execute(
        f"SELECT project FROM event_rows {idx} WHERE hidden = 0 ORDER BY project LIMIT 1"
    ).fetchone()
    while project:
        project = project[0]
        cwd = db.execute(
            f"SELECT cwd FROM event_rows {idx} WHERE hidden = 0 AND project = ? ORDER BY cwd "
            f"LIMIT 1",
            (project,),
        ).fetchone()
        while cwd:
            cwd = cwd[0]
            if cwd in allowed:
                yield project, cwd
            cwd = db.execute(
                f"SELECT cwd FROM event_rows {idx} WHERE hidden = 0 AND project = ? AND cwd > ? "
                f"ORDER BY cwd LIMIT 1",
                (project, cwd),
            ).fetchone()
        project = db.execute(
            f"SELECT project FROM event_rows {idx} WHERE hidden = 0 AND project > ? ORDER BY "
            f"project LIMIT 1",
            (project,),
        ).fetchone()


def first_seen(db: sqlite3.Connection, allowed=None) -> dict[str, str]:
    """Each project's earliest unhidden event time over allowed folders: one MIN probe per allowed
    pair.
    """
    out: dict[str, str] = {}
    for project, cwd in allowed_pairs(db, allowed):
        at = db.execute(
            "SELECT MIN(at) FROM event_rows INDEXED BY events_first_seen WHERE hidden = 0 AND "
            "project = ? AND cwd = ?",
            (project, cwd),
        ).fetchone()[0]
        if project not in out or at < out[project]:
            out[project] = at
    return out

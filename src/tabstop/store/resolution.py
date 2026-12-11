"""Resolve authorized operands without changing existing project identities.

The turn reader supplies an admitted operand and a stable evidence key. This layer does not
parse transcripts or infer note associations. Paths remain the registry of local identities.
"""

import os
import sqlite3
from pathlib import Path

from tabstop.core import projects
from tabstop.core.slim import dataclass
from tabstop.core.viewprojects import unique_names

from .scope import ignored_paths, scope_folders
from .transactions import writing


@dataclass(frozen=True)
class Resolved:
    project: str
    worktree_root: str
    project_root: str


def physical_path(path: str) -> str:
    """Resolve a missing leaf through an existing ancestor, refusing broken symlinks."""
    if not os.path.isabs(path):
        return ""
    ancestor = Path(path)
    missing = []
    try:
        while not ancestor.exists():
            if ancestor.is_symlink() or ancestor.parent == ancestor:
                return ""
            missing.append(ancestor.name)
            ancestor = ancestor.parent
        if missing and not ancestor.is_dir():
            return ""
        return str(ancestor.resolve(strict=True).joinpath(*reversed(missing)))
    except (OSError, RuntimeError):
        return ""


def git_identity(root: Path) -> str:
    """The verified main root, or the submodule itself when it has no shared Git directory."""
    return str(root) if (root / ".git").is_dir() else projects.git_file_root(str(root), strict=True)


def roots_of(physical: str) -> tuple[str, str]:
    """Nearest physical worktree and its main root, or no verifiable repository."""
    path = Path(physical)
    for root in (path, *path.parents):
        if os.path.lexists(root / ".git"):
            return str(root), git_identity(root)
    return "", ""


def authorized(db: sqlite3.Connection, path: str, main: str = "") -> bool:
    ignored = ignored_paths(db)
    routes = (path, os.path.realpath(path), main)
    exclusions = [*ignored, *(os.path.realpath(p) for p in ignored)]
    if any(projects.is_ignored(route, exclusions) for route in routes if route):
        return False
    scope = scope_folders(db)
    return projects.EVERYTHING in scope or path in scope or bool(main and main in scope)


def resolve_path(db: sqlite3.Connection, path: str) -> Resolved | None:
    """Resolve one absolute operand. Never register or fall back to a containing project."""
    physical = physical_path(path)
    if not physical:
        return None
    root, main = roots_of(physical)
    if not main or main in projects.broad_places():
        return None
    ignored = ignored_paths(db)
    excluded = [*ignored, *(os.path.realpath(p) for p in ignored)]
    if any(projects.is_ignored(route, excluded) for route in (os.path.abspath(path), physical)):
        return None
    registered = dict(db.execute("SELECT path, project FROM project_paths"))
    identity_root = root if root in registered else main
    if not authorized(db, identity_root, main) or not authorized(db, root, main):
        return None
    # A registered nested boundary that vanished must never become its parent's evidence.
    if any(
        projects.is_inside(physical, old) and projects.is_inside(old, root) and old != root
        for old in registered
    ):
        return None
    project = registered.get(identity_root, projects.project_id(identity_root))
    return Resolved(project, root, identity_root)


def remember_evidence(
    db: sqlite3.Connection, session: str, turn: int, key: str, kind: str, path: str
) -> Resolved | None:
    """Persist one authorized identity in the caller's ingestion transaction, once.

    The caller owns source admission and turn suppression. A reset cursor must not reinterpret
    evidence already accepted at this stable event and operand key after a filesystem move.
    """
    with writing(db):
        held = db.execute(
            "SELECT project, worktree_root FROM turn_evidence "
            "WHERE session = ? AND turn = ? AND evidence_key = ?",
            (session, turn, key),
        ).fetchone()
        if held:
            if kind == "successful_change":
                db.execute(
                    "UPDATE turn_evidence SET kind = 'successful_change' "
                    "WHERE session = ? AND turn = ? AND evidence_key = ? "
                    "AND kind = 'attempted_change'",
                    (session, turn, key),
                )
            return Resolved(held["project"], held["worktree_root"], "")
        resolved = resolve_path(db, path)
        if resolved is None:
            return None
        db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
            (resolved.project_root, resolved.project),
        )
        db.execute(
            "INSERT INTO turn_evidence VALUES (?, ?, ?, ?, ?, ?)",
            (session, turn, key, kind, resolved.project, resolved.worktree_root),
        )
        return resolved


def visible_paths(db: sqlite3.Connection) -> dict[str, str]:
    """Registered paths permitted by today's scope, including separately registered worktrees."""
    result = {}
    for path, project in db.execute("SELECT path, project FROM project_paths ORDER BY path"):
        _, main = roots_of(os.path.realpath(path))
        if authorized(db, path, main):
            result[path] = project
    return result


def start_project(db: sqlite3.Connection, folder: str) -> str:
    """The project a session started in, when it may show: a repository, or a plain folder that
    Tabstop is on for. Empty when it is neither."""
    if not folder:
        return ""
    found = resolve_path(db, folder)
    if found is not None:
        return found.project
    root = projects.attribute(folder, db=None)  # where the session began, with no snapshot open
    held = db.execute("SELECT project FROM project_paths WHERE path = ?", (root,)).fetchone()
    project = held["project"] if held else projects.project_id(root)
    return project if root and project in visible_paths(db).values() else ""


def aliases(db: sqlite3.Connection) -> dict[str, set[str]]:
    """The names each registered path goes by, and the projects each name means."""
    paths = visible_paths(db)
    names = unique_names({path: path for path in paths})
    found: dict[str, set[str]] = {}
    for path, project in paths.items():
        for name in (projects.base_name(path), names[path]):
            found.setdefault(name.casefold(), set()).add(project)
    return found


def registered_identity(db: sqlite3.Connection, cwd: str, root: str) -> tuple[str, str]:
    """Keep the old reader's non-Git behavior while honoring existing or merged Git identities.

    Called after source and event authorization. The original event remains immutable.
    """
    resolved = resolve_path(db, cwd)
    if resolved is not None:
        return resolved.project_root, resolved.project
    held = db.execute("SELECT project FROM project_paths WHERE path = ?", (root,)).fetchone()
    return root, held[0] if held else projects.project_id(root)

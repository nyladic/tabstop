"""The folders Tabstop is turned on for, the ignore list and who may read a transcript."""

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from tabstop.core.projects import (
    EVERYTHING,
    Scope,
    has_our_hook,
    hold_owners,
    is_inside,
    maybe_holds,
    owners_in_scope,
    project_root,
)
from tabstop.core.slim import dataclass

from . import transactions
from .meta import meta_value, set_meta
from .paths import codex_module, imports_dir, is_rollout_name, owning_session


def hooked_folders(db: sqlite3.Connection) -> list[str]:
    """Find the stored projects Claude Code's own settings already turn Tabstop on for."""
    checked: dict[str, bool] = {}

    def hooked(folder: str) -> bool:
        if folder not in checked:
            checked[folder] = has_our_hook(Path(folder) / ".claude" / "settings.local.json")
        return checked[folder]

    home = os.path.realpath(Path.home())
    found: set[str] = set()
    places: dict[str, set[str]] = {}
    for row in db.execute("SELECT path FROM project_paths"):
        if hooked(
            row[0]
        ):  # a project with no recorded session folder is turned on only by a hook in its own root
            found.add(project_root(row[0]))
    for cwd, root in db.execute(
        "SELECT DISTINCT cwd, root FROM event_rows UNION SELECT DISTINCT cwd, root FROM test_runs"
    ).fetchall():
        if root and cwd:
            places.setdefault(root, set()).add(cwd)
    for root, folders in places.items():
        for start in folders:
            place = start
            while place and place not in (home, os.path.dirname(place)):
                if hooked(place):
                    found.add(project_root(root))
                    break
                place = os.path.dirname(place)
            if project_root(root) in found:
                break
    return sorted(found)


def scope_folders(db: sqlite3.Connection) -> list[str]:
    """List where Tabstop may read: the folders the user turned it on for, or the single entry for
    every folder. Empty means off.
    """
    return [row["path"] for row in db.execute("SELECT path FROM read_scope")]


def bump_scope(db: sqlite3.Connection) -> None:
    """Count a change of scope, so a batch prepared before it can tell that the answer it was
    prepared under has moved.
    """
    set_meta(db, "scope_generation", (meta_value(db, "scope_generation") or 0) + 1)


def add_scope(db: sqlite3.Connection, folder: str | None, now: datetime | None = None) -> str:
    """Turn reading on for every folder (None) or for one folder. Returns what was added. A source
    where lines were left out for scope is forgotten as read, once it may be read again, so its
    whole history is read from the start; what it stored stays.
    """
    path = project_root(folder) if folder else EVERYTHING
    db.execute(
        "INSERT OR IGNORE INTO read_scope (path, at) VALUES (?, ?)",
        (path, (now or datetime.now(timezone.utc)).isoformat()),
    )
    bump_scope(db)
    scope = scope_folders(db)
    for (skipped,) in db.execute("SELECT path FROM scope_skips").fetchall():
        if readable(db, Path(skipped), scope):
            for table in (
                "sources",
                "codex_sources",
                "source_ranges",
                "test_cursors",
                "scope_skips",
            ):
                db.execute(f"DELETE FROM {table} WHERE path = ?", (skipped,))
    return path


def record_install(
    db: sqlite3.Connection,
    folder: str,
    root: str,
    empty_hooks: int = 0,
    now: datetime | None = None,
    fresh: bool = False,
) -> None:
    """Remember that install changed the settings file of this folder, which is inside the project
    whose root is `root`. `empty_hooks` is a bit set: bit 0 says the file had an empty `hooks`
    setting, and bit n says the event number n of HOOK_EVENTS was an empty list, which uninstall
    then gives back. A later install keeps the first record, unless `fresh` says the file held
    none of Tabstop's hooks, so this install changed it from what the owner has now."""
    at = (now or datetime.now(timezone.utc)).isoformat()
    db.execute(
        "INSERT OR IGNORE INTO installs (folder, root, at, empty_hooks) VALUES (?, ?, ?, ?)",
        (folder, root, at, int(empty_hooks)),
    )
    if fresh:
        db.execute(
            "UPDATE installs SET empty_hooks = ? WHERE folder = ?", (int(empty_hooks), folder)
        )


# what `outputStyle` held before install, where STYLE_NULL is a key that was there and set to null
STYLE_ABSENT, STYLE_DEFAULT, STYLE_OURS, STYLE_NULL = 0, 1, 2, 3


def record_style(db: sqlite3.Connection, folder: str, created: bool, before: int) -> None:
    """Remember, when the status style is first turned on for a folder, whether install wrote the
    style file and what `outputStyle` held. A later install keeps the first record."""
    if db.execute("SELECT 1 FROM meta WHERE key = ?", (f"style_file:{folder}",)).fetchone():
        return
    set_meta(db, f"style_file:{folder}", int(created))
    set_meta(db, f"style_before:{folder}", before)


def style_record(db: sqlite3.Connection, folder: str) -> tuple[bool, int] | None:
    """(install wrote the style file, what `outputStyle` held before), or None without a record."""
    made = meta_value(db, f"style_file:{folder}")
    before = meta_value(db, f"style_before:{folder}")
    return None if made is None or before is None else (bool(made), before)


def forget_style(db: sqlite3.Connection, folder: str) -> None:
    db.execute(
        "DELETE FROM meta WHERE key IN (?, ?)", (f"style_file:{folder}", f"style_before:{folder}")
    )


HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "Stop")  # the events install adds a hook to


def empty_bits(hooks: object, whole_empty: bool) -> int:
    """The `record_install` bit set for these settings: bit 0 when `hooks` was `{}`, and one bit
    for each of Tabstop's events that was an empty list."""
    bits = int(whole_empty)
    for number, event in enumerate(HOOK_EVENTS, 1):
        if isinstance(hooks, dict) and hooks.get(event) == []:
            bits |= 1 << number
    return bits


def had_empty_hooks(db: sqlite3.Connection, folder: str) -> bool:
    """Whether the settings of this installed folder held an empty `hooks` before install."""
    row = db.execute("SELECT empty_hooks FROM installs WHERE folder = ?", (folder,)).fetchone()
    return bool(row and row["empty_hooks"] & 1)


def had_empty_events(db: sqlite3.Connection, folder: str) -> list[str]:
    """The events of Tabstop that were empty lists in this installed folder before install."""
    row = db.execute("SELECT empty_hooks FROM installs WHERE folder = ?", (folder,)).fetchone()
    bits = row["empty_hooks"] if row else 0
    return [event for number, event in enumerate(HOOK_EVENTS, 1) if bits & (1 << number)]


def install_folders(db: sqlite3.Connection, folder: str) -> list[str]:
    """The folders whose settings install changed for the project that holds `folder`, oldest
    first. A project turned on before install kept this record has none, and its root stands in,
    since that is the folder an older install wrote to."""
    root = project_root(folder)
    found = [
        row["folder"]
        for row in db.execute(
            "SELECT folder FROM installs WHERE root = ? ORDER BY at, folder", (root,)
        )
    ]
    return found or [root]


def scope_entries(db: sqlite3.Connection, folder: str) -> list[str]:
    """The entries that turn one folder's project on: its own, and any older entry for a folder
    inside that same project (one an earlier build kept)."""
    root = project_root(folder)
    return [
        path
        for (path,) in db.execute("SELECT path FROM read_scope").fetchall()
        if path != EVERYTHING and (path == root or project_root(path) == root)
    ]


def remove_scope(db: sqlite3.Connection, folder: str | None) -> None:
    """Turn reading off for every folder (None) or for one folder. What was stored stays, and stops
    showing. A project's entry goes with any older entry for a folder inside that same project.
    """
    if folder is None:
        db.execute("DELETE FROM read_scope WHERE path = ?", (EVERYTHING,))
    else:
        for path in scope_entries(db, folder):
            db.execute("DELETE FROM read_scope WHERE path = ?", (path,))
        db.execute("DELETE FROM installs WHERE root = ?", (project_root(folder),))
    bump_scope(db)


def readable(db: sqlite3.Connection, path: Path, scope: list[str] | None = None) -> bool:
    """Say whether Tabstop may open a transcript: always what the user loaded with init, otherwise
    only a file in a folder Claude Code named after a chosen folder, or a worktree of it, or
    somewhere under either. This is decided from the folder's name alone, so a conversation outside
    the scope is never opened. Each line is checked again as it is stored. A subagent file follows
    its session."""
    path = Path(path)
    if is_rollout_name(
        path
    ):  # the cheap file-name test first: only a Codex rollout loads the Codex module
        verdict = codex_module().readable(
            db, path
        )  # a file named like a Codex rollout is decided here, first and finally
        if verdict is not None:
            return verdict
    if is_inside(str(path), str(imports_dir())):
        return True
    scope = scope_folders(db) if scope is None else scope
    if EVERYTHING in scope:
        return True
    return bool(scope) and maybe_holds(Path(owning_session(path)[1]).parent.name, scope)


@dataclass(frozen=True)
class Admission:
    """What one request learned about whether it may open one transcript: the path, the scope
    generation and scope it was decided under, the ignores, the Codex verdict (None for any file not
    named like a rollout), the real folders whose slug is the transcript's folder name (None when
    the walk was not needed), and the verdict itself.
    """

    path: str
    scope_generation: int | None
    scope: tuple[str, ...]
    ignores: tuple[str, ...]
    codex: bool | None
    owners: tuple[str, ...] | None
    admitted: bool


def admit(db: sqlite3.Connection, path: Path) -> Admission:
    """Decide once whether a transcript may be opened, so a request does not walk the filesystem for
    the same answer again. The ownership discovery is the one `maybe_holds` does; here its result is
    kept.
    """
    path = Path(path)
    scope = tuple(scope_folders(db))
    ignores = tuple(ignored_paths(db))
    verdict = codex_module().readable(db, path) if is_rollout_name(path) else None
    owners = None
    if verdict is not None:
        admitted = verdict
    elif is_inside(str(path), str(imports_dir())) or EVERYTHING in scope:
        admitted = True
    elif not scope:
        admitted = False
    else:
        found = hold_owners(Path(owning_session(path)[1]).parent.name, list(scope))
        owners = None if found is None else tuple(sorted(found))
        admitted = found is not None and owners_in_scope(found, list(scope))
    # The generation is read after the walk. A scope change that landed during the walk is not seen
    # by the first check; the pre-open check in prepare_batch always asks `readable` in full, and
    # the commit compares the generation it prepared under.
    return Admission(
        str(path), meta_value(db, "scope_generation"), scope, ignores, verdict, owners, admitted
    )


def admission_holds(db: sqlite3.Connection, path: Path, admission: Admission | None) -> bool | None:
    """The admission's verdict when it still applies to this path under the scope as it is now,
    otherwise None (ask `readable`).
    """
    if admission is None or admission.path != str(path):
        return None
    if (
        meta_value(db, "scope_generation") != admission.scope_generation
        or tuple(scope_folders(db)) != admission.scope
    ):
        return None
    return admission.admitted


def ignored_paths(db: sqlite3.Connection) -> list[str]:
    """List the folders the user has shut out of Tabstop."""
    return [row["path"] for row in db.execute("SELECT path FROM ignored")]


def ignore(db: sqlite3.Connection, folder: str, now: datetime | None = None) -> str:
    """Shut a folder out: nothing new from it is stored, what was stored stops showing, and every
    turn that involved it is removed. The folder is kept as typed too when that differs from where
    it resolves, since a conversation may show either.
    """
    from . import checkpoint, privacy

    path = os.path.realpath(folder)
    spelled = sorted({path, os.path.abspath(folder)})
    prefix = path.rstrip("/") + "/"
    within = "({column} = ? OR substr({column}, 1, ?) = ?)"
    args = (path, len(prefix), prefix)
    seen: dict = {}
    found = privacy.private_turns(db, spelled, seen)  # read before the lock, so no hook waits
    db.execute("BEGIN IMMEDIATE")
    try:
        at = (now or datetime.now(timezone.utc)).isoformat()
        for one in spelled:
            db.execute("INSERT OR IGNORE INTO ignored (path, at) VALUES (?, ?)", (one, at))
        privacy.revoke(db, spelled)
        privacy.remove(db, found)
        db.execute(
            f"UPDATE event_rows SET hidden = 1 WHERE {within.format(column='cwd')} OR "
            f"{within.format(column='root')}",
            args * 2,
        )
        db.execute(
            f"UPDATE work SET hidden = 1 WHERE {within.format(column='cwd')} OR project IN "
            f"(SELECT project FROM project_paths WHERE {within.format(column='path')})",
            args * 2,
        )
        db.execute(
            f"UPDATE test_runs SET hidden = 1 WHERE {within.format(column='cwd')} OR "
            f"{within.format(column='root')}",
            args * 2,
        )
        db.execute(
            f"DELETE FROM pending_tests WHERE {within.format(column='cwd')} OR "
            f"{within.format(column='root')}",
            args * 2,
        )
        db.execute("COMMIT")
    except BaseException:
        transactions.rollback(db)  # a failed COMMIT may already have ended it
        raise
    grown = privacy.private_turns(db, spelled, seen)
    if (
        grown
    ):  # a session wrote to its transcript meanwhile, and what is read from now on is checked
        with transactions.writing(db):
            privacy.remove(db, grown)
    checkpoint.settle(db, checkpoint.ERASE_WAIT_MS)
    return path


def note_skips(db: sqlite3.Connection, path: Path, scope: Scope) -> None:
    """Remember that lines of this source were left out for scope, so it is read again from its
    start when the scope widens.
    """
    if scope.skipped:
        db.execute("INSERT OR IGNORE INTO scope_skips (path) VALUES (?)", (str(path),))


def project_hidden(project: str, shown: set[str] | None, everything: bool) -> bool:
    """Whether the projects that may show leave this message's project out (the same rule as the
    command line's `in_view`).
    """
    return shown is not None and project not in shown and not (everything and not project)

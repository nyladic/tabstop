"""Decide which folders may be turned on or off."""

import os
from pathlib import Path

from tabstop.cli.settings import settings_path
from tabstop.core.projects import HOOK_MARKS, stray_git
from tabstop.render.text import home_path
from tabstop.store import connection, paths, scope

SYSTEM_FOLDERS = (
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/boot",
    "/proc",
    "/sys",
    "/dev",
    "/var",
    "/run",
    "/opt",
    "/root",
    "/private/etc",
    "/private/var",
    "/System",
    "/Library",
)  # macOS: /etc and /var are links into /private, which realpath returns


TEMP_FOLDERS = ("/tmp", "/var/tmp")


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def has_install(path: Path) -> bool:
    """Tell whether Tabstop is on here: its hooks are in the folder's settings, or it is chosen."""
    try:
        if any(mark in settings_path(str(path)).read_text() for mark in HOOK_MARKS):
            return True
    except OSError:
        pass
    if not paths.default_db_path().exists():
        return False  # no store yet: nothing can be turned on, and a refusal must not create one
    db = connection.connect()
    try:
        return os.path.realpath(str(path)) in scope.scope_folders(db)
    finally:
        db.close()


def refuse_target(folder: str, dev: bool, uninstalling: bool = False) -> str:
    """Return why this folder cannot be installed or uninstalled, or '' when it can.

    `dev` (a non-default store) relaxes the temporary-folder rule and nothing else. An uninstall of
    a folder Tabstop is on skips every rule but 'missing' and 'a file', so an old install can still
    be removed.
    """
    given = os.path.abspath(folder)
    if not os.path.exists(folder):
        # as written: a symlink followed by ".." resolves as the system would, not lexically
        return f"Tabstop found no folder at {home_path(folder)}"
    if not os.path.isdir(folder):
        return f"{home_path(folder)} is a file, not a folder"
    real = os.path.realpath(folder)
    if uninstalling and has_install(Path(real)):
        return ""
    if stray := stray_git(real):
        return stray_line(folder, stray)
    temps, relaxed = temporary_roots()
    for candidate in dict.fromkeys((given, real)):
        reason = refuse_candidate(candidate, folder, dev, temps, relaxed, uninstalling)
        if reason:
            return reason
    return ""


def stray_line(folder: str, stray: str) -> str:
    """The one plain line for a folder whose repository is the filesystem root, the home folder or
    a system temp folder, which is no project."""
    return (
        f"{home_path(folder)} sits under a stray repository at {home_path(stray)}, which is too "
        f"broad to be a project, so Tabstop files nothing for it. A tool such as Codex's sandbox "
        f"can create it for a while, so try again, or remove that .git, or use a folder with a "
        f"repository of its own."
    )


def temporary_roots() -> tuple[set[str], set[str]]:
    """Return the temporary folders, and the part of them a dev store may use."""
    builtin = {root for base in TEMP_FOLDERS for root in (base, os.path.realpath(base))}
    temps = builtin | {
        root
        for base in (os.environ.get("TMPDIR") or "",)
        if base
        for root in (base, os.path.realpath(base))
    }
    relaxed = builtin | {
        root for root in temps if root not in SYSTEM_FOLDERS
    }  # TMPDIR=/var must not open /var
    return temps, relaxed


def refuse_candidate(
    candidate: str, folder: str, dev: bool, temps, relaxed, uninstalling: bool = False
) -> str:
    """Say why one spelling of the folder is refused, or '' when it passes."""
    home = os.path.realpath(str(Path.home()))
    if candidate == "/" or candidate in (home, str(Path.home())):
        verb = "uninstall" if uninstalling else "install"
        return f"{home_path(folder)} is too broad, so {verb} a project folder inside it instead"

    if any(inside(candidate, root) for root in temps) and not dev:
        return f"{home_path(folder)} is a temporary folder"
    # Only /tmp, /var/tmp and the TMPDIR folder (under /var on macOS) are relaxed, and only for
    # a dev store.
    exempt = dev and any(inside(candidate, root) for root in relaxed)
    if not exempt and any(inside(candidate, root) for root in SYSTEM_FOLDERS):
        return f"{home_path(folder)} is a system folder"
    return ""

"""Decide which project a line of a transcript belongs to, from its folder."""

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

@lru_cache(maxsize=512)
def git_root(folder: str) -> str:
    """Find a folder's main repository, so worktrees and subfolders count as one place. Empty when there is none."""
    path = Path(folder)
    for candidate in (path, *path.parents):
        git = candidate / ".git"
        if git.is_dir():
            return str(candidate)
        if git.is_file():
            pointer = git.read_text(errors="replace").strip()
            match = re.match(r"gitdir:\s*(.+)/\.git/worktrees/[^/]+$", pointer)
            return os.path.realpath(match.group(1)) if match else str(candidate)
    return ""


def is_inside(path: str, parent: str) -> bool:
    """Say whether a path is a folder or anything under it."""
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def is_throwaway(path: str) -> bool:
    """Say whether a path is in a temporary folder, where nothing is meant to last."""
    return any(is_inside(path, os.path.realpath(place)) for place in ("/tmp", tempfile.gettempdir()))


def no_project_place(path: str) -> bool:
    """Name the places that say nothing about what is being worked on."""
    return path in (os.path.realpath(Path.home()), Path(path).anchor) or is_throwaway(path)


def attribute(cwd: str, current: str = "") -> str:
    """Decide a line's project root from its folder and the session's current root. Empty means no project."""
    if not cwd:
        return current
    path = os.path.realpath(cwd)
    root = git_root(path)
    if root:
        return root
    if current and is_inside(path, current):
        return current
    if no_project_place(path):
        return current
    return path


def locate(cwd: str, current: str) -> tuple[str, str]:
    """Give a transcript line's real folder and project root."""
    return os.path.realpath(cwd), attribute(cwd, current)


def project_id(root: str) -> str:
    """Name a project by its first real path, so a shared folder name can never join two projects."""
    return "p" + hashlib.sha1(root.encode()).hexdigest()[:8] if root else ""


def is_ignored(path: str, ignored: list[str]) -> bool:
    """Say whether a folder is shut out."""
    return any(is_inside(path, parent) for parent in ignored)


def base_name(root: str) -> str:
    """Return a project's plain folder name."""
    return Path(root).name.lower()


HOOK_MARK = "# tabstop-hook"
HOOK_MARKS = (HOOK_MARK,)
EVERYTHING = "*"  # The scope entry that means every folder; a folder entry is always an absolute path, so the two never meet.


def claude_home() -> Path:
    """Find Claude Code's own folder, which the user can move."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def has_our_hook(settings: Path) -> bool:
    """Say whether a Claude Code settings file holds a Tabstop hook, under this name or an old one."""
    try:
        hooks = json.loads(settings.read_text()).get("hooks", {})
        return any(str(one.get("command", "")).endswith(HOOK_MARKS) for groups in hooks.values() for group in groups for one in group.get("hooks", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def slug(path: str) -> str:
    """The name Claude Code gives the folder that holds a session's transcripts: the folder the session started in, with every
    character that is not a letter or a digit replaced by a dash."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def worktrees(folder: str) -> list[str]:
    """List the git worktrees of a repository, from the pointer files git keeps in it. Nothing is run and no transcript is opened."""
    found = []
    try:
        names = sorted(os.listdir(Path(folder) / ".git" / "worktrees"))
    except OSError:
        return found
    for name in names:
        try:
            pointer = (Path(folder) / ".git" / "worktrees" / name / "gitdir").read_text(errors="replace").strip()
        except OSError:
            continue
        if pointer.endswith("/.git"):
            found.append(os.path.realpath(pointer[:-len("/.git")]))
    return found


SKIPPED_FOLDERS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
SUBFOLDER_DEPTH = 4


def project_root(folder: str) -> str:
    """Name the project a folder belongs to: its main repository (a worktree counts as that repository), or, for a folder that is
    in no repository, the folder itself. This is the only unit a scope holds."""
    path = os.path.realpath(folder)
    return git_root(path) or path


def listing(folder: str) -> list[str]:
    """List a folder's subfolder names, by name only. Nothing inside any file is read."""
    try:
        with os.scandir(folder) as entries:
            return sorted(entry.name for entry in entries if entry.is_dir(follow_symlinks=False))
    except OSError:
        return []


def holds_slug(root: str, name: str) -> bool:
    """Say whether Claude Code would name a transcript folder `name` for a session that started in `root` or in a real subfolder of
    it (four levels down at most; .git, node_modules, virtual environments, build output and hidden folders never hold one)."""
    if name == slug(root):
        return True

    def walk(folder: str, depth: int) -> bool:
        for child in listing(folder):
            if child in SKIPPED_FOLDERS or child.startswith("."):
                continue
            path = os.path.join(folder, child)
            made = slug(path)
            if made == name or (depth < SUBFOLDER_DEPTH and name.startswith(made + "-") and walk(path, depth + 1)):
                return True
        return False
    return name.startswith(slug(root) + "-") and walk(root, 1)


def real_owners(name: str) -> list[str]:
    """Find the real folders whose slug is `name`, by listing only the folders whose own slug begins it. Two different folders can
    share a slug, such as /work/shop/private and /work/shop-private, and the slug alone cannot say which one a session was in."""
    found: list[str] = []

    def walk(folder: str) -> None:
        for child in listing(folder):
            path = os.path.join(folder, child)
            made = slug(path)
            if made == name:
                found.append(path)
            if made == name or name.startswith(made + "-"):
                walk(path)
    walk("/")
    return found


def scope_roots(scope: list[str]) -> list[str]:
    """Every folder a scope reads: each project's root and its git worktrees."""
    return [one for folder in scope if folder != EVERYTHING for one in (folder, *worktrees(folder))]


def maybe_holds(folder_name: str, scope: list[str]) -> bool:
    """Say, from a transcript folder's name and the folder listing alone, whether it holds sessions of a chosen project: the name is
    exactly the slug of a chosen root, one of its worktrees, or a real subfolder of them. A name that merely begins like one is not
    opened. The real folder that owns the name must itself belong to a chosen project (membership, not physical containment, so a
    nested independent repository does not count), and when more than one real folder has that slug the name proves nothing and is not opened."""
    roots = scope_roots(scope)
    if not any(holds_slug(root, folder_name) for root in roots):
        return False
    owners = {os.path.realpath(owner) for owner in real_owners(folder_name)}
    return len(owners) <= 1 and all(event_in_scope(owner, scope) for owner in owners)


def in_scope(root: str, scope: list[str]) -> bool:
    """Say whether a project may show: it is one of the chosen projects, or, for a project that is no repository, it lies inside a
    chosen folder that is none either. An empty scope allows nothing."""
    if EVERYTHING in scope:
        return True
    if not root:
        return False
    if root in scope:
        return True
    return not git_root(root) and any(is_inside(root, folder) for folder in scope if not git_root(folder))


def event_in_scope(cwd: str, scope: list[str]) -> bool:
    """Say whether one line of a transcript may be stored, from the folder it actually ran in and nothing inherited: that folder's
    repository is a chosen project, or, in no repository, it lies inside a chosen folder that is none. Home, the filesystem root and
    temporary folders belong to no project, so a project scope never admits them (unless it was installed there)."""
    if EVERYTHING in scope:
        return True
    if not cwd:
        return False
    cwd = os.path.realpath(cwd)
    root = git_root(cwd)
    if root:
        return root in scope
    return any(is_inside(cwd, folder) for folder in scope if not git_root(folder))


class Scope:
    """The projects reading is turned on for, checked for each line stored. It remembers whether any line was left out, so the
    source can be read again from its start when more projects are turned on."""

    def __init__(self, folders: list[str]):
        self.folders = list(folders)
        self.skipped = False

    def allows(self, cwd: str, root: str = "") -> bool:
        """The line's own folder decides. The project root is only for display and is never consulted."""
        found = event_in_scope(cwd, self.folders)
        self.skipped = self.skipped or not found
        return found


def register_scope(db) -> None:
    """Give SQL on this connection `tabstop_in_scope(cwd)`: whether a line that ran in that folder may show, under the scope as it is now.
    Every query that selects stored rows by project alone also asks this of each row's own folder."""
    scope = [row[0] for row in db.execute("SELECT path FROM read_scope")]
    db.create_function("tabstop_in_scope", 1, lambda cwd: event_in_scope(cwd or "", scope), deterministic=True)
    paths: dict[str, list[str]] = {}
    for path, project in db.execute("SELECT path, project FROM project_paths"):
        paths.setdefault(project, []).append(path)
    # What `tabstop init` loaded has no folder of its own in older stores: the user named the project, so its project decides.
    named: dict[str, set[str]] = {}
    for project, found in paths.items():
        for path in found:
            named.setdefault(base_name(path), set()).add(project)

    def project_in_scope(project: str, name: str) -> bool:
        """The project the note names decides: by its ID, or in the oldest stores, where init kept only the name, by that name, and
        only when exactly one stored project has it. Two projects sharing a name cannot be told apart, so neither may claim the note."""
        if not project:
            owners = named.get(name or "", set())
            if len(owners) != 1:
                return False
            project = next(iter(owners))
        return any(event_in_scope(path, scope) for path in paths.get(project, []))

    db.create_function("tabstop_project_in_scope", 2, project_in_scope, deterministic=True)

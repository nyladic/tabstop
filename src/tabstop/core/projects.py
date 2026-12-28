"""Decide which project a line of a transcript belongs to, from its folder."""

import hashlib
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from tabstop.core import jsontext, safeopen
from tabstop.store.paths import refuse_real_claude

TYPE_CHECKING = False  # a bare name, so a type checker reads the import and a run never does
if TYPE_CHECKING:
    from tabstop.core.readctx import ReadContext

_one_read: ContextVar[dict | None] = ContextVar("one_read", default=None)


@contextmanager
def one_read():
    """Within one read of many transcripts, list each repository's worktrees once and remember
    which transcript folders cannot hold a chosen project's sessions. A repository with hundreds of
    agent worktrees made a read take minutes, asking the same thing for every file.

    Only a "no" is remembered (see `hold_owners`): a file it wrongly leaves out is read next time.
    Every "yes" is checked against worktrees listed again, and the scope is part of every key, so
    turning a folder off is seen at once.
    """
    if _one_read.get() is None:
        forget_filesystem_answers()  # a new pass sees the folders as they are now
    token = _one_read.set(_one_read.get() if _one_read.get() is not None else {})
    try:
        yield
    finally:
        _one_read.reset(token)


def forget_filesystem_answers() -> None:
    """Drop what the process learned of which folders are repositories, so a long-lived process
    that starts another read pass never reuses an answer for a folder that has since become one,
    stopped being one or moved."""
    git_root.cache_clear()
    runscan = sys.modules.get("tabstop.ingest.runscan")  # not loaded means nothing to forget
    if runscan is not None:
        runscan.top_of.cache_clear()


def remembered(key: tuple, work):
    """The answer to `work()`, kept for the rest of the read when one is going on."""
    kept = _one_read.get()
    if kept is None:
        return work()
    if key not in kept:
        kept[key] = work()
    return kept[key]


SYSTEM_TEMP = ("/tmp", "/var/tmp", "/dev/shm")


@lru_cache(maxsize=512)
def git_root(folder: str) -> str:
    """Find a folder's main repository, so worktrees and subfolders count as one place.

    Empty when there is none.
    """
    path = Path(folder)
    for candidate in (path, *path.parents):
        git = candidate / ".git"
        if git.is_dir():
            return str(candidate)
        if git.is_file():
            return git_file_root(str(candidate))
    return ""


def pointed_folder(target: str, base: str) -> str:
    """The real path a git pointer names. A relative one (git 2.48 and later, with
    `worktree.useRelativePaths`) is read from the folder of the file that holds it, never from the
    folder the process happens to be in."""
    return os.path.realpath(target if os.path.isabs(target) else os.path.join(base, target))


POINTER_BYTES = 4096


def pointer_text(path: Path) -> str:
    """The text of a git pointer file. OSError for a link, a pipe, a device, a file past 4 KB or
    one holding a NUL, which no path can, and nothing waits on any of them."""
    data = b""
    with safeopen.open_regular(path) as handle:
        while len(data) <= POINTER_BYTES:
            chunk = handle.read(POINTER_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
    if len(data) > POINTER_BYTES or b"\0" in data:
        raise OSError("the git pointer file cannot be read")
    return data.decode("utf-8", "replace").strip()


def git_file_root(folder: str, *, strict: bool = False) -> str:
    """Resolve the Git directory and commondir relative to their containing files.

    Strict evidence resolution requires extant pointers. The legacy folder reader keeps its
    historical answer for incomplete old pointers when no commondir is available.
    """
    try:
        pointer = pointer_text(Path(folder) / ".git")
        match = re.fullmatch(r"gitdir:\s*(.+)", pointer)
        if match is None:
            return "" if strict else folder
        gitdir = Path(pointed_folder(match.group(1), folder))
        if strict and not gitdir.is_dir():
            return ""
        common = gitdir / "commondir"
        if os.path.lexists(common):
            target = pointer_text(common)
            shared = Path(pointed_folder(target, str(gitdir)))
            return (
                str(shared.parent) if target and shared.name == ".git" and shared.is_dir() else ""
            )
        legacy = re.fullmatch(r"(.+)/\.git/worktrees/[^/]+", match.group(1))
        return pointed_folder(legacy.group(1), folder) if legacy and not strict else folder
    except (OSError, RuntimeError):
        return ""


class Facts:
    """Filesystem facts for ONE authorization build.

    They are the real path of each directory and the repository root above it, each asked of the
    filesystem once per distinct directory instead of once per folder and ancestor.

    It lives for one `authorize_folders` call and is dropped with it, so no verdict reaches the next
    snapshot.
    """

    def __init__(self):
        self.real: dict[str, str] = {}
        self.roots: dict[str, str] = {}

    def realpath(self, path: str) -> str:
        found = self.real.get(path)
        if found is not None:
            return found
        parent, name = os.path.split(path)
        if not name or parent == path or not os.path.isabs(path):
            found = os.path.realpath(path)
        else:
            candidate = (
                os.path.join(self.realpath(parent), name)
                if name not in (".", "..")
                else os.path.realpath(path)
            )
            found = os.path.realpath(candidate) if os.path.islink(candidate) else candidate
        self.real[path] = found
        return found

    def git_root(self, folder: str) -> str:
        """`git_root` for an already-real folder, from the memo of its ancestors."""
        found = self.roots.get(folder)
        if found is not None:
            return found
        git = os.path.join(folder, ".git")
        if os.path.isdir(git):
            found = folder
        elif os.path.isfile(git):
            found = git_file_root(folder)
        else:
            parent = os.path.dirname(folder)
            found = "" if parent == folder else self.git_root(parent)
        self.roots[folder] = found
        return found


def is_inside(path: str, parent: str) -> bool:
    """Say whether a path is a folder or anything under it."""
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def is_throwaway(path: str) -> bool:
    """Say whether a path is in a temporary folder, where nothing is meant to last.

    The path is a real path, as every caller resolves it first (inside a snapshot the resolution is
    the snapshot's); the temporary folders are compared by their real paths.
    """
    return any(
        is_inside(path, os.path.realpath(place)) for place in ("/tmp", tempfile.gettempdir())
    )


def broad_places() -> frozenset[str]:
    """Folders no repository may stand for: the filesystem root, the user's home folder and the
    top-level system temporary folders. Their `.git`, when there is one, is a stray."""
    return _broad(str(Path.home()), tempfile.gettempdir())


@lru_cache(maxsize=8)
def _broad(home: str, temp: str) -> frozenset[str]:
    places = {"/", os.path.realpath(home), *(os.path.realpath(one) for one in SYSTEM_TEMP)}
    temp = os.path.realpath(temp)
    # a system temp, top-level or the per-user folder macOS gives (/private/var/folders/xx/yy/T),
    # not a scratch folder somebody made under a home
    if os.path.dirname(temp) == "/" or temp.startswith(("/private/var/folders/", "/var/folders/")):
        places.add(temp)
    return frozenset(places)


def stray_git(folder: str) -> str:
    """The `.git` that makes a broad place the project of `folder`, or '' when it is not one."""
    root = git_root(os.path.realpath(folder))
    return os.path.join(root, ".git") if root and root in broad_places() else ""


def no_project_place(path: str) -> bool:
    """Name the places that say nothing about what is being worked on."""
    return path in (os.path.realpath(Path.home()), Path(path).anchor) or is_throwaway(path)


def attribute(cwd: str, current: str = "", facts: "Facts | None" = None, db=None) -> str:
    """Decide a line's project root from its folder and the session's current root.

    Empty means no project. `db`, when given, names the connection the answer is for: with a
    snapshot open on it the caller must pass that snapshot's `facts`, or this raises SnapshotOpen.
    """
    if db is not None:
        require_facts(db, facts, "attribute")
    if not cwd:
        return current
    path = facts.realpath(cwd) if facts is not None else os.path.realpath(cwd)
    root = facts.git_root(path) if facts is not None else git_root(path)
    if root and root in broad_places():  # a stray .git: file nothing under it, as for no project
        return current
    if root:
        return root
    if current and is_inside(path, current):
        return current
    if no_project_place(path):
        return current
    return path


def locate(cwd: str, current: str) -> tuple[str, str]:
    """Give a transcript line's real folder and project root."""
    return os.path.realpath(cwd), attribute(
        cwd, current, db=None
    )  # db=None: ingest reads a transcript line, with no store snapshot involved


def project_id(root: str) -> str:
    """Name a project by its first real path, so a shared folder name never joins two projects."""
    return "p" + hashlib.sha1(root.encode()).hexdigest()[:8] if root else ""


def is_ignored(path: str, ignored: list[str]) -> bool:
    """Say whether a folder is shut out."""
    return any(is_inside(path, parent) for parent in ignored)


def base_name(root: str) -> str:
    """Return a project's plain folder name."""
    from tabstop.core import (
        textclean,  # loaded here, since textclean is not needed by hooks at import
    )

    return textclean.folder_name(root).lower()


HOOK_MARK = "# tabstop-hook"
HOOK_MARKS = (HOOK_MARK,)
# The three hooks, with their timeouts in seconds: the one list Claude Code's install, Codex's
# install and the plugin file are all made from.
HOOKS = (("SessionStart", "hook", 15), ("UserPromptSubmit", "prompt", 5), ("Stop", "stop", 5))
# The scope entry that means every folder. A folder entry is always an absolute path, so the two
# never meet.
EVERYTHING = "*"


def claude_home() -> Path:
    """Find Claude Code's own folder, which the user can move."""
    return refuse_real_claude(Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"))


def has_our_hook(settings: Path) -> bool:
    """Say whether a Claude Code settings file holds a Tabstop hook, under this or an old name.
    An event, group or entry of an odd shape is skipped, so it hides nothing around it."""
    try:
        hooks = jsontext.loads(settings.read_text()).get("hooks", {})
    except (OSError, ValueError, AttributeError):
        return False
    return hooks_have_ours(hooks)


def hooks_have_ours(hooks: object) -> bool:
    """Say whether a settings `hooks` value holds a command Tabstop wrote."""
    if not isinstance(hooks, dict):
        return False
    for groups in hooks.values():
        for group in groups if isinstance(groups, list) else ():
            entries = group.get("hooks") if isinstance(group, dict) else None
            for one in entries if isinstance(entries, list) else ():
                command = one.get("command") if isinstance(one, dict) else None
                if isinstance(command, str) and command.endswith(HOOK_MARKS):
                    return True
    return False


def slug(path: str) -> str:
    """The name Claude Code gives the folder that holds a session's transcripts.

    It is the folder the session started in, with every character that is not a letter or a digit
    replaced by a dash.
    """
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def worktrees(folder: str) -> list[str]:
    """List the git worktrees of a repository, from the pointer files git keeps in it.

    Nothing is run and no transcript is opened.
    """
    return [tree for tree, _ in worktree_pointers(folder)]


def worktree_pointers(folder: str) -> list[tuple[str, Path]]:
    """Each git worktree of a repository with the pointer file that names it."""
    found: list[tuple[str, Path]] = []
    try:
        names = sorted(os.listdir(Path(folder) / ".git" / "worktrees"))
    except OSError:
        return found
    for name in names:
        pointer = Path(folder) / ".git" / "worktrees" / name / "gitdir"
        tree = pointed_tree(pointer)
        if tree:
            found.append((tree, pointer))
    return found


def pointed_tree(pointer: Path) -> str:
    """The worktree a pointer file names now, or empty."""
    try:
        text = pointer_text(pointer)
    except OSError:
        return ""
    return (
        pointed_folder(text[: -len("/.git")], str(pointer.parent)) if text.endswith("/.git") else ""
    )


SKIPPED_FOLDERS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
SUBFOLDER_DEPTH = 4


def project_root(folder: str) -> str:
    """Name the project a folder belongs to: its main repository (a worktree counts as that
    repository), or, for a folder that is in no repository, the folder itself.

    This is the only unit a scope holds.
    """
    path = os.path.realpath(folder)
    root = git_root(path)
    return path if root in broad_places() else root or path  # a stray repository is no project


def listing(folder: str) -> list[str]:
    """List a folder's subfolder names, by name only. Nothing inside any file is read."""
    try:
        with os.scandir(folder) as entries:
            return sorted(entry.name for entry in entries if entry.is_dir(follow_symlinks=False))
    except OSError:
        return []


def macos_link(path: str) -> str:
    """The way a session could have reached a folder under /private on macOS.

    There /var, /etc and /tmp are links into it, so this is the path without the /private.

    Empty for any other path, and wherever that top-level folder is not a link.
    """
    match = re.match(r"/private(/(var|etc|tmp)(/|$))", path)
    return path[len("/private") :] if match and os.path.islink("/" + match.group(2)) else ""


def holds_slug(root: str, name: str) -> bool:
    """Say whether Claude Code would name a transcript folder `name` for a session that started in
    `root` or in a real subfolder of it (four levels down at most; .git, node_modules, virtual
    environments, build output and hidden folders never hold one).
    """

    def slugs(path: str) -> set[str]:
        made = {slug(path)}
        link = macos_link(path)
        if link:
            made.add(slug(link))
        return made

    if name in slugs(root):
        return True

    def walk(folder: str, depth: int) -> bool:
        for child in listing(folder):
            if child in SKIPPED_FOLDERS or child.startswith("."):
                continue
            path = os.path.join(folder, child)
            if name in slugs(path) or (
                depth < SUBFOLDER_DEPTH
                and any(name.startswith(made + "-") for made in slugs(path))
                and walk(path, depth + 1)
            ):
                return True
        return False

    return any(name.startswith(made + "-") for made in slugs(root)) and walk(root, 1)


def real_owners(name: str) -> list[str]:
    """Find the real folders whose slug is `name`, by listing only the folders whose own slug begins
    it.

    Two different folders can share a slug, such as /work/shop/private and /work/shop-private, and
    the slug alone cannot say which one a session was in.
    """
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


def scope_listing(scope: list[str]) -> tuple[tuple[str, Path | None, set[str]], ...]:
    """Each folder a scope reads, with the pointer file that makes it a worktree (None for a chosen
    folder) and the transcript folder names Claude Code gives it.

    Within one read the list is kept until a repository's worktree folder changes, which git does
    whenever it adds or removes a worktree.
    """
    stamps = tuple(worktrees_stamp(folder) for folder in scope if folder != EVERYTHING)
    return remembered(("roots", tuple(scope), stamps), lambda: listed(scope))


def listed(scope: list[str]) -> tuple[tuple[str, Path | None, set[str]], ...]:
    return tuple(
        (root, pointer, root_slugs(root))
        for folder in scope
        if folder != EVERYTHING
        for root, pointer in ((folder, None), *worktree_pointers(folder))
    )


def root_slugs(root: str) -> set[str]:
    made = {slug(root)}
    link = macos_link(root)
    if link:
        made.add(slug(link))
    return made


def worktrees_stamp(folder: str) -> int | None:
    try:  # a plain string path: every admission check asks this for each chosen folder
        return os.stat(os.path.join(folder, ".git", "worktrees")).st_mtime_ns
    except OSError:
        return None


def maybe_holds(folder_name: str, scope: list[str]) -> bool:
    """Say, from a transcript folder's name and the folder listing alone, whether it holds sessions.

    They must be sessions of a chosen project: the name is exactly the slug of a chosen root, one
    of its worktrees, or a real subfolder of them.

    A name that merely begins like one is not opened. The real folder that owns the name must itself
    belong to a chosen project (membership, not physical containment, so a nested independent
    repository does not count), and when more than one real folder has that slug the name proves
    nothing and is not opened.
    """
    owners = hold_owners(folder_name, scope)
    return owners is not None and owners_in_scope(owners, scope)


def hold_owners(folder_name: str, scope: list[str]) -> frozenset[str] | None:
    """The ownership discovery of `maybe_holds`:

    None when no chosen root can hold a folder of this name, otherwise the real folders that own the
    name. Kept apart so a request can do the walk once and keep its result (an Admission).

    Within one read only a "no" is kept, and at worst it leaves a file for the next read. A "yes"
    is never taken from what was kept: it is given only for a root that is a chosen folder, or a
    worktree whose pointer file still names it, read again now.
    """
    listing = scope_listing(scope)
    roots = tuple(root for root, _, _ in listing)
    if not remembered(("holds", folder_name, roots), lambda: could_hold(listing, folder_name)):
        return None
    remembering = _one_read.get() is not None  # outside a read, roots were just listed
    if remembering and not still_held(scope_listing(scope), folder_name):
        return None
    names = [folder_name]
    link = re.match(r"-(var|etc|tmp)-", folder_name)
    if link and os.path.islink(
        "/" + link.group(1)
    ):  # macOS: a session started through /var is owned by the folder under /private/var
        names.append("-private" + folder_name)
    return frozenset(os.path.realpath(owner) for name in names for owner in real_owners(name))


def could_hold(listing, folder_name: str) -> bool:
    """Ask only the roots whose name the folder name starts with: holds_slug says no to any other
    without looking, and a scope can list hundreds of worktrees."""
    return any(
        holds_slug(root, folder_name)
        for root, _, made in listing
        if any(folder_name == one or folder_name.startswith(one + "-") for one in made)
    )


def still_held(listing, folder_name: str) -> bool:
    """A kept yes, asked again of the filesystem for the few roots whose name it starts with."""
    return any(
        holds_slug(root, folder_name) and (pointer is None or pointed_tree(pointer) == root)
        for root, pointer, made in listing
        if any(folder_name == one or folder_name.startswith(one + "-") for one in made)
    )


def owners_in_scope(owners, scope: list[str]) -> bool:
    """A name proves a chosen project only when exactly one real folder owns it (or none that
    disagrees) and that folder is in scope.
    """
    return len(owners) <= 1 and all(
        event_in_scope(owner, scope, db=None) for owner in owners
    )  # db=None: ingest decides which transcript folders to open, with no snapshot


def in_scope(root: str, scope: list[str], facts: "Facts | None" = None, db=None) -> bool:
    """Say whether a project may show.

    It is one of the chosen projects, or, for a project that is no repository, it lies inside a
    chosen folder that is none either.

    An empty scope allows nothing.
    """
    if db is not None:
        require_facts(db, facts, "in_scope")
    if EVERYTHING in scope:
        return True
    if not root:
        return False
    if root in scope:
        return True
    root_of = facts.git_root if facts is not None else git_root
    return not root_of(root) and any(
        is_inside(root, folder) for folder in scope if not root_of(folder)
    )


def event_in_scope(cwd: str, scope: list[str], facts: "Facts | None" = None, db=None) -> bool:
    """Say whether one line of a transcript may be stored, from the folder it actually ran in and
    nothing inherited: that folder's repository is a chosen project, or, in no repository, it lies
    inside a chosen folder that is none.

    Home, the filesystem root and temporary folders belong to no project, so a project scope never
    admits them (unless it was installed there).
    """
    if db is not None:
        require_facts(db, facts, "event_in_scope")
    if EVERYTHING in scope:
        return True
    if not cwd:
        return False
    if facts is not None:
        cwd = facts.realpath(cwd)
        root = facts.git_root(cwd)
        if root:
            return root in scope
        return any(is_inside(cwd, folder) for folder in scope if not facts.git_root(folder))
    cwd = os.path.realpath(cwd)
    root = git_root(cwd)
    if root:
        return root in scope
    return any(is_inside(cwd, folder) for folder in scope if not git_root(folder))


class Scope:
    """The projects reading is turned on for, checked for each line stored.

    It remembers whether any line was left out, so the source can be read again from its start when
    more projects are turned on.
    """

    def __init__(self, folders: list[str]):
        self.folders = list(folders)
        self.skipped = False

    def allows(self, cwd: str, root: str = "") -> bool:  # noqa: ARG002 -- kept for callers
        """The line's own folder decides.

        The project root is only for display and is never consulted.
        """
        found = event_in_scope(
            cwd, self.folders, db=None
        )  # db=None: the ingest scope check of one transcript line has no store snapshot
        self.skipped = self.skipped or not found
        return found


def load_temp(db, name: str, select: str, values: list, key: str) -> None:
    """Replace TEMP TABLE `name` with the rows `select` reads from the JSON list `values`.

    The table is made from a select, not filled by inserts, so a read counts no change on the
    connection (`total_changes`), and nothing is written to the store file.
    """
    db.execute(f"DROP TABLE IF EXISTS temp.{name}")
    db.execute(f"CREATE TEMP TABLE {name} AS {select}", (json.dumps(values),))
    db.execute(f"CREATE INDEX temp.{name}_key ON {name} ({key})")


# Connection -> the ReadContext open on it (keyed by the connection object, never counted). While
# one is open, its tables are the only membership.
_OPEN: "dict[object, ReadContext]" = {}


class SnapshotOpen(RuntimeError):
    """Authorization was asked to rebuild the membership tables inside an open read snapshot."""


def open_snapshot(db):
    """The ReadContext open on this connection, or None."""
    return _OPEN.get(db)


def snapshot_facts(db):
    """The open snapshot's filesystem facts (so a re-judged path agrees with the snapshot), or None
    outside one.
    """
    ctx = _OPEN.get(db)
    return getattr(ctx, "facts", None)


def register_snapshot(db, ctx) -> None:
    _OPEN[db] = ctx


def release_snapshot(db, ctx) -> None:
    if _OPEN.get(db) is ctx:
        del _OPEN[db]


def snapshot_allowed(db) -> frozenset:
    """The folders of the open snapshot's `allowed_folders` table."""
    return frozenset(row[0] for row in db.execute("SELECT cwd FROM allowed_folders"))


def ensure_allowed(db, scope, facts: "Facts | None" = None) -> frozenset:
    """The allowed folders for a reader: the open snapshot's own set when one is open on this
    connection (never rebuilt), else one fresh build now (a command that is not a read surface may
    authorize once).
    """
    if db in _OPEN:
        return snapshot_allowed(db)
    return authorize_folders(db, scope, facts)


def ensure_init(db, scope, allowed=None, facts: "Facts | None" = None) -> frozenset:
    """`allowed_init` the same way: the open snapshot's pairs, else one fresh build."""
    if db in _OPEN:
        return (
            frozenset(tuple(row) for row in db.execute("SELECT project, named FROM allowed_init"))
            if _has_table(db, "allowed_init")
            else frozenset()
        )
    return authorize_init(db, scope, allowed, facts)


def _has_table(db, name: str) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_temp_master WHERE name = ?", (name,)).fetchone()
        is not None
    )


def snapshot_admits(db, cwd: str) -> bool:
    """Whether the open snapshot admits a folder.

    Its allowed set decides every inventoried folder; one the inventory lacks is judged with the
    snapshot's facts against the snapshot's own scope and ignores.

    Outside a snapshot: a fresh judgement.
    """
    ctx = _OPEN.get(db)
    if ctx is None:
        return event_in_scope(cwd, scope_of(db), db=db) and not is_ignored(
            cwd, [r[0] for r in db.execute("SELECT path FROM ignored")]
        )
    if cwd in snapshot_allowed(db):
        return True
    if db.execute("SELECT 1 FROM folders WHERE cwd = ?", (cwd,)).fetchone():
        return False
    return event_in_scope(cwd, list(ctx.snapshot.scope), ctx.facts, db=db) and not is_ignored(
        cwd, list(ctx.snapshot.ignored)
    )


def scope_of(db) -> list[str]:
    return [r[0] for r in db.execute("SELECT path FROM read_scope")]


def require_facts(db, facts, what: str) -> None:
    """A fresh resolver for a connection with an open snapshot must be handed that snapshot's facts
    explicitly.
    """
    ctx = _OPEN.get(db)
    if ctx is not None and facts is not getattr(ctx, "facts", None):
        raise SnapshotOpen(
            f"{what} was called on a connection with an open read snapshot "
            "without that snapshot's facts"
        )


def refuse_in_snapshot(db, what: str) -> None:
    if db in _OPEN:
        raise SnapshotOpen(
            f"{what} would rebuild the allowed tables inside an open read snapshot, so "
            "read the snapshot's tables instead"
        )


def authorize_folders(db, scope, facts: "Facts | None" = None) -> frozenset:
    """The distinct folders of the inventory that the scope admits right now, less ignored ones.

    Every build resolves the filesystem fresh: the repository-root cache is cleared first, so a
    long-lived process never reuses a verdict across snapshots. The result is also loaded as TEMP
    TABLE `allowed_folders (cwd)` for queries to join. A name that is not a path (a transcript
    folder's slug) is asked once like the rest but is never allowed.
    """
    refuse_in_snapshot(db, "authorize_folders")
    git_root.cache_clear()
    scope = list(scope)
    ignored = [row[0] for row in db.execute("SELECT path FROM ignored")]
    allowed = set()
    facts = (
        Facts() if facts is None else facts
    )  # the snapshot's filesystem facts (or this call's own), dropped with it
    for (cwd,) in db.execute("SELECT cwd FROM folders").fetchall():
        verdict = event_in_scope(cwd, scope, facts, db=db)
        if verdict and (cwd == "" or os.path.isabs(cwd)) and not is_ignored(cwd, ignored):
            allowed.add(cwd)
    if EVERYTHING in scope:
        # The empty folder is an identity even when no row has it yet: everything allows it, an
        # empty scope allows nothing.
        allowed.add("")
    load_temp(
        db, "allowed_folders", "SELECT value AS cwd FROM json_each(?)", sorted(allowed), "cwd"
    )
    return frozenset(allowed)


def _authorized_paths(db, scope: list, allowed, facts) -> dict[str, list[str]]:
    """Each project's paths that the scope admits and the ignores leave."""
    ignored = [row[0] for row in db.execute("SELECT path FROM ignored")]
    inventory = (
        {row[0] for row in db.execute("SELECT cwd FROM folders")} if allowed is not None else set()
    )
    paths: dict[str, list[str]] = {}
    for path, project in db.execute("SELECT path, project FROM project_paths"):
        ok = (
            (path in allowed)
            if path in inventory
            else event_in_scope(path, scope, facts, db=db) and not is_ignored(path, ignored)
        )  # a folder already decided is not asked again
        if ok:
            paths.setdefault(project, []).append(path)
    return paths


def authorize_init(db, scope, allowed=None, facts: "Facts | None" = None) -> frozenset:
    """Who owns the empty-folder notes `init` imported, from authorized project paths only.

    A note names its project by ID, or in the oldest stores only by name, and then the one
    authorized project with that name owns it (two authorized projects sharing the name own it for
    neither).

    Loads TEMP TABLE `allowed_init (project, named)` for the notes that may show, and returns the
    pairs.
    """
    refuse_in_snapshot(db, "authorize_init")
    paths = _authorized_paths(db, list(scope), allowed, facts)
    named: dict[str, set[str]] = {}
    for project, found in paths.items():
        for path in found:
            named.setdefault(base_name(path), set()).add(project)
    pairs = set()
    for project, name in db.execute(
        "SELECT DISTINCT n.project, n.named FROM note_rows n "
        "JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
        "WHERE n.event_ref >= 'init-' AND n.event_ref < 'init.' "
        "AND e.cwd = '' AND e.ref LIKE 'init-%'"
    ).fetchall():  # the range uses notes_event: work follows the init notes, not all notes
        owner = project
        if not owner:
            owners = named.get(name or "", set())
            owner = next(iter(owners)) if len(owners) == 1 else ""
        if owner and owner in paths:
            pairs.add((project, name))
    load_temp(
        db,
        "allowed_init",
        "SELECT json_extract(value, '$[0]') AS project, "
        "json_extract(value, '$[1]') AS named FROM json_each(?)",
        [list(pair) for pair in sorted(pairs)],
        "project, named",
    )
    return frozenset(pairs)

"""Read and write the Claude Code settings files that hold Tabstop's hooks."""

import contextlib
import hashlib
import json
import os
import shlex
from pathlib import Path

from tabstop.cli.output import command_path, fail, say
from tabstop.core import jsontext
from tabstop.core.projects import HOOK_MARKS, claude_home, is_inside
from tabstop.render import text as render_text
from tabstop.store import paths
from tabstop.store.atomic import write_private


def settings_path(folder: str | None) -> Path:
    """Use one folder's uncommitted settings, or the user's own, never a shared file."""
    if folder:
        return Path(folder) / ".claude" / "settings.local.json"
    return claude_home() / "settings.json"


def hooks_have_shape(hooks: object) -> bool:
    """Whether `hooks` is what Claude Code writes, so every reader may walk it. An event holds a
    list of groups, a group is an object, and its own `hooks` is a list of objects."""
    return isinstance(hooks, dict) and all(
        isinstance(groups, list)
        and all(
            isinstance(group, dict)
            and isinstance(group.get("hooks", []), list)
            and all(isinstance(one, dict) for one in group.get("hooks", []))
            for group in groups
        )
        for groups in hooks.values()
    )


def read_settings(path: Path, retry: str = "tabstop install <folder>", strict: bool = True) -> dict:
    """Read settings, and leave a file alone when its shape is not what Claude Code writes. Only
    install needs the whole shape, because it adds hooks. Uninstall passes `strict=False`, so it
    walks an odd shape tolerantly and removes only Tabstop's own entries, and it still refuses a
    file whose `hooks` is not an object, where nothing of ours can be told apart."""
    try:
        settings = jsontext.loads(path.read_text()) if path.exists() else {}
    except (ValueError, OSError):
        fail(
            f"{render_text.home_path(str(path))} could not be read, so it was left alone",
            f"Fix that file, then run {retry}.",
        )
    hooks = settings.get("hooks", {}) if isinstance(settings, dict) else None
    if not isinstance(hooks, dict) or (strict and not hooks_have_shape(hooks)):
        fail(
            f"{render_text.home_path(str(path))} has an unexpected shape, so it was left alone",
            f"Fix that file, then run {retry}.",
        )
    return settings


def refuse_outside_link(path: Path, folder: str, retry: str) -> Path:
    """Resolve a project's settings file once and return where it really is, which is where it is
    read and written. Leave everything alone when that is outside the project, because its
    `.claude` folder or settings file is a link out of it, so a cloned repo can't steer Tabstop's
    write elsewhere. A link that stays inside is written through. The user's own settings are never
    checked here."""
    home = os.path.realpath(folder)
    target = Path(os.path.realpath(path))
    if not is_inside(str(target), home):
        link = next((link for link in (path.parent, path) if link.is_symlink()), path)
        shown = render_text.printable(render_text.tilde(str(link)))
        where = render_text.printable(render_text.tilde(home))
        fail(
            f"{shown} is a link that leads outside {where}, so it was left alone",
            f"Remove the link, then run {retry}.",
        )
    return target


def refuse_new_link(target: Path, folder: str, retry: str) -> None:
    """At the write: a resolved target has no link in it, so a link in its folders below the
    project, or at the file, appeared after the check, and the write is refused."""
    home = Path(os.path.realpath(folder))
    part = home
    for name in target.relative_to(home).parts:
        part = part / name
        if part.is_symlink():
            fail(
                f"{render_text.printable(render_text.tilde(str(part)))} became a link after "
                "Tabstop checked it, so it was left alone",
                f"Remove the link, then run {retry}.",
            )


def write_settings(path: Path, settings: dict, folder: str | None = None, retry: str = "") -> None:
    """Write settings in one step, keeping the file's permissions. A project's (`folder`) go to
    exactly the path refuse_outside_link resolved and checked, never resolved again, and a link
    found there now is refused. The user's own are written through any link."""
    target = path if folder else path.resolve()
    with contextlib.suppress(FileExistsError):  # a link in the way is refused just below
        target.parent.mkdir(parents=True, exist_ok=True)
    if folder:
        refuse_new_link(target, folder, retry)
    keep_first_copy(target)
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o600
    write_private(target, json.dumps(settings, indent=2) + "\n", mode)


def keep_first_copy(target: Path) -> None:
    """Copy settings Tabstop has not touched into its store, outside any repo, so they are never
    committed by accident.
    """
    name = hashlib.sha1(str(target).encode()).hexdigest()[:12]
    backup = paths.default_db_path().parent / "backups" / f"{name}-{target.name}"
    if backup.exists() or not target.exists():
        return
    text = target.read_text()
    if any(mark in text for mark in HOOK_MARKS) or not jsontext.loads(text.strip() or "{}"):
        return
    backup.parent.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup.parent.mkdir(exist_ok=True, mode=0o700)
    write_private(backup, text)
    say(
        render_text.printable(
            f"A copy of your settings from before Tabstop is in {render_text.tilde(str(backup))}"
        )
    )


def without_ours(hooks: dict) -> dict:
    """Return the hooks with only Tabstop's own removed, so other tools keep theirs."""
    kept = {}
    for event, groups in hooks.items():
        left = []
        for group in groups if isinstance(groups, list) else []:
            inner = group.get("hooks", []) if isinstance(group, dict) else []
            inner = inner if isinstance(inner, list) else []
            others = [
                one
                for one in inner
                if not (isinstance(one, dict) and str(one.get("command", "")).endswith(HOOK_MARKS))
            ]
            if len(others) == len(inner):
                left.append(group)
            elif others:
                left.append({**group, "hooks": others})
        if left or not groups or not isinstance(groups, list):  # an event that was empty stays
            kept[event] = left if isinstance(groups, list) else groups
    return kept


def session_settings_files(folder: str | None) -> list[Path]:
    """Every project and local settings file Claude Code loads hooks from for a session started in
    `folder`, and nothing else. Checked live (Claude Code 2.1.339) in a repository root, a
    subfolder, a linked worktree and a worktree subfolder: the starting folder's own
    `.claude/settings.json` and `.claude/settings.local.json`, plus the main checkout's root
    `.claude/settings.local.json`, which is shared by the repository and all its worktrees. A
    folder between the root and the start, and a worktree's own root when the start is below it,
    are not read. Outside a repository, or where the root is a broad place, only the folder's own
    files count. Install, status and folders all ask this one function."""
    if not folder:
        return []
    from tabstop.core import projects

    here = os.path.realpath(folder)
    files = [Path(here) / ".claude" / name for name in ("settings.local.json", "settings.json")]
    root = projects.project_root(here)
    if root != here:
        files.append(Path(root) / ".claude" / "settings.local.json")
    return files


def owned_settings_files(folder: str | None) -> list[Path]:
    """The files of `session_settings_files` that belong to the checkout `folder` is in. In a linked
    worktree the main checkout's local file is read by the session too, but it is the main
    repository's own, so a change made from the worktree never touches it."""
    from tabstop.core import projects

    files = session_settings_files(folder)
    if not folder or not in_linked_worktree(os.path.realpath(folder)):
        return files
    root = Path(projects.project_root(folder)) / ".claude"
    return [one for one in files if one.parent != root]


def in_linked_worktree(path: str) -> bool:
    """Whether the nearest repository above `path` is a linked worktree (its `.git` is a file)."""
    here = Path(path)
    for candidate in (here, *here.parents):
        if (candidate / ".git").is_file():
            return True
        if (candidate / ".git").is_dir():
            return False
    return False


def our_hook_lines(path: Path) -> list[str]:
    """The commands of the Tabstop hooks a settings file holds. A file that is missing or cannot be
    read holds none."""
    try:
        hooks = jsontext.loads(path.read_text()).get("hooks", {})
        lines = [
            str(one.get("command", ""))
            for groups in hooks.values()
            for group in groups
            for one in group.get("hooks", [])
        ]
    except (OSError, ValueError, AttributeError, TypeError):
        return []
    return [line for line in lines if line.endswith(HOOK_MARKS)]


def runs_by(line: str, mine: str) -> bool:
    """Whether a hook line starts the program `mine` names, by the real path of its executable and
    its script, not by how the command is spelled (a link, `python -m`, a dev copy)."""
    try:
        theirs, ours = shlex.split(line)[:2], shlex.split(mine)[:2]
    except ValueError:
        return False
    return len(theirs) == len(ours) == 2 and [os.path.realpath(one) for one in theirs] == [
        os.path.realpath(one) for one in ours
    ]


def stale_hook_files(folder: str | None, with_plugin: bool = False) -> list[Path]:
    """The settings files, of the folder and of the user, that hold a Tabstop hook which can answer
    beside the plugin: one run by another program than this one (an older copy takes no part in
    anything newer), and, when the plugin is on, any Tabstop hook at all, since a plugin and a
    settings hook both run. A file that cannot be read has nothing to say here."""
    from tabstop.hooks.session import real_command

    mine = real_command()
    places = [settings_path(None)]
    places += session_settings_files(folder)
    found = []
    for path in places:
        ours = our_hook_lines(path)
        if ours and (with_plugin or any(not runs_by(line, mine) for line in ours)):
            found.append(path)
    return found


def stale_hook_warning(folder: str | None) -> str:
    """Name each settings file that holds hooks beside the plugin, or another Tabstop's hooks, and
    the one command that removes them, or give an empty string when there are none."""
    from tabstop.cli import coverage

    lines = []
    if not stale_hook_files(folder, True):
        return ""  # no settings hook of ours, so the plugin is not asked
    for path in stale_hook_files(folder, coverage.claude_plugin(folder or "").state == coverage.ON):
        shown = render_text.printable(render_text.home_path(str(path)))
        if path == settings_path(None):
            fix = "tabstop uninstall --hooks-only --global"
        else:
            holder = str(path.parent.parent)  # the folder whose settings file holds the hook
            fix = f"tabstop uninstall --hooks-only {command_path(holder)}"
        lines.append(
            f"{shown} runs Tabstop hooks beside the plugin or another Tabstop, so a call can "
            f"answer twice. To remove them, run {fix}."
        )
    return "\n".join(lines)

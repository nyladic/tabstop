"""Turn Tabstop on or off for one project folder."""

import contextlib
import copy
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from tabstop.cli import coverage, emit, style
from tabstop.cli.commands import folders as folders_module
from tabstop.cli.commands.codex import install_codex, uninstall_codex
from tabstop.cli.commands.folders import installed
from tabstop.cli.output import command_path, fail, screen_width, styler
from tabstop.cli.settings import (
    read_settings,
    refuse_new_link,
    refuse_outside_link,
    settings_path,
    without_ours,
    write_private,
    write_settings,
)
from tabstop.cli.target import refuse_target
from tabstop.core import gitrun, projects
from tabstop.core.projects import HOOK_MARK, HOOK_MARKS, hooks_have_ours, is_inside
from tabstop.hooks.session import real_command
from tabstop.render import grid, text
from tabstop.store import connection, paths
from tabstop.store import scope as store_scope

LISTED = 3  # worktrees and other folders a screen names before "and N more"
STYLE_ROW = (
    "style",
    "replies here use short status lines. Switch it off in Claude Code with /output-style default",
)


def reads_text(folder: str, project: str | None) -> str:
    """Say what Tabstop will read, because turning it on is consent to exactly that.

    The unit is a project: a repository (a subfolder turns on the whole repository, with its git
    worktrees, including ones added later) or a folder in no repository.
    """
    scope = "its subfolders and its git worktrees, including ones added later"
    if project and project != folder:
        return f"{project}, {scope}, because {folder} is inside that repository"
    return f"{folder}, {scope}"


def more_items(label: str, names: list[str]) -> list[tuple]:
    """Rows naming the first few places, then where the rest are listed."""
    items = [("" if number else label, name) for number, name in enumerate(names[:LISTED])]
    if len(names) > LISTED:
        items.append(("", f"and {len(names) - LISTED} more in tabstop folders"))
    return items


def welcome(
    settings: str,
    store: str,
    style=text.plain,
    folder: str = "",
    trees: Sequence[str] = (),
    project: str | None = None,
    width: int = grid.MAX_WIDTH,
    extra: Sequence[tuple] = (),
    hooks_said: str | None = None,
    name: str = "",
) -> str:
    """Return what `tabstop install` prints. `hooks_said` is what was done to the settings file,
    taken from the write itself, and None when nothing was done to it. `name` is the project's
    name, which the first line of a new session names, so the last row says what to look for."""
    done = hooks_said if hooks_said is not None else f"hooks in {settings}"
    items = [
        *([("changed", done)] if done else []),
        ("" if done else "changed", f"your record in {store}"),
        ("reads", reads_text(folder, project)),
        *more_items("worktrees", list(trees)),
        ("stores", "the text of your conversations, on this computer only"),
        ("", "no model runs when you read it"),
        *extra,
        ("next", "restart Claude Code, because open sessions are not affected"),
        (
            "check",
            "a new session there starts with a line from Tabstop"
            + (f" about {name}" if name else ""),
        ),
    ]
    return grid.screen("install", [folder, "on"], items, "", width, style)


def check_style(folder: str, settings: dict, retry: str) -> Path:
    """Refuse before anything is written when the folder already uses another output style, or
    holds a style file of its own at Tabstop's name. Return where the style file goes."""
    chosen = settings.get("outputStyle")
    if chosen not in (*style.OFF_STYLES, style.STYLE_NAME):
        shown = text.printable(text.tilde(os.path.realpath(folder)))
        fail(
            f"{shown} already uses the output style {text.printable(str(chosen))}, so nothing "
            "changed",
            "To use Tabstop's instead, run /output-style default in Claude Code, then run "
            f"{retry}.",
        )
    target = refuse_outside_link(style.style_path(folder), folder, retry)
    if style.is_ours(target) is False:
        fail(
            f"{text.printable(text.tilde(str(target)))} holds a style of your own, so it was "
            "left alone",
            f"Move it away, then run {retry}.",
        )
    return target


def style_before(settings: dict) -> int:
    """What `outputStyle` holds now, as the record uninstall gives back. A key set to null is its
    own shape, apart from a key that is not there."""
    if "outputStyle" not in settings:
        return store_scope.STYLE_ABSENT
    value = settings["outputStyle"]
    if value is not None and not isinstance(value, str):
        return store_scope.STYLE_ABSENT  # a list or object is no style, and is never a dict key
    return {
        None: store_scope.STYLE_NULL,
        "default": store_scope.STYLE_DEFAULT,
        style.STYLE_NAME: store_scope.STYLE_OURS,
    }.get(value, store_scope.STYLE_ABSENT)


def write_style(target: Path, folder: str, retry: str) -> None:
    """Write the style file before the settings name it, so they never name a missing style."""
    with contextlib.suppress(FileExistsError):  # a link in the way is refused just below
        target.parent.mkdir(parents=True, exist_ok=True)
    refuse_new_link(target, folder, retry)
    if not style.is_ours(target):
        write_private(target, style.STYLE_TEXT, 0o644)


def ignored_folder(folder: str) -> str:
    """The folder, or the project it belongs to (a worktree's main repository), when the user
    ignored it or a folder holding it, so nothing from it is stored; else ''."""
    db = connection.connect()
    try:
        ignored = store_scope.ignored_paths(db)
    finally:
        db.close()
    for path in dict.fromkeys((os.path.realpath(folder), projects.project_root(folder))):
        if projects.is_ignored(path, ignored):
            return path
    return ""


PLUGIN_ROW = (
    "The Tabstop plugin is on in Claude Code, so it runs the hooks and none were written here. "
    "If you remove the plugin, run this install again."
)


def take_out_session_copies(folder: str, target: Path, retry: str) -> None:
    """With the plugin on, a Tabstop hook of ours in any other settings file the session reads
    (see `session_settings_files`) would run beside the plugin. It is taken out of the files this
    checkout owns, and every other key and hook stays. A file outside that set, another worktree's
    or the main repository's own, is never opened."""
    from tabstop.cli.settings import our_hook_lines, owned_settings_files

    for path in owned_settings_files(folder):
        if path == target or not our_hook_lines(path):
            continue
        base = str(path.parent.parent)
        file = refuse_outside_link(path, base, retry)  # a link out of the folder is left alone
        if file == target:
            continue
        data = read_settings(file, retry)
        hooks = without_ours(data.get("hooks", {}))
        if hooks or data.get("hooks") == {}:
            data["hooks"] = hooks
        else:
            data.pop("hooks", None)
        write_settings(file, data, base, retry)


def install(  # noqa: PLR0912, PLR0915 - one linear walk over the settings, split would hide the order
    folder: str | None,
    status_style: bool = False,
    codex_too: bool = False,
    force_hooks: bool = False,
) -> None:
    """Add the three hooks, replacing any older Tabstop path and keeping everything else. With
    `status_style`, also turn on the status reply style for this folder."""
    from tabstop.ingest import codex  # loaded when a command needs it, not when a hook starts

    path = settings_path(folder)
    named = cast("str", folder)  # the old every-project install passes None, and is not typed
    retry = f"tabstop install {command_path(folder)}" if folder else "tabstop install <folder>"
    target = refuse_outside_link(path, folder, retry) if folder else path  # what is read is written
    settings = read_settings(target, retry)
    style_target = check_style(named, settings, retry) if status_style else None
    made = style_target is not None and style.is_ours(style_target) is None
    was = style_before(settings)
    before = copy.deepcopy(settings)
    hooks = without_ours(settings.get("hooks", {}))
    answer = (  # --hooks asks nothing and writes them, as an owner who knows
        coverage.Plugin(coverage.OFF) if force_hooks else coverage.claude_plugin(folder or "")
    )
    by_plugin = answer.state == coverage.ON  # when on, the plugin is the one source
    unknown = answer.state == coverage.UNKNOWN  # never read as off: nothing is decided here
    if unknown:
        hooks = settings.get("hooks", {})  # as they stand: neither added to nor taken out
    for event, command, seconds in projects.HOOKS:
        if by_plugin or unknown:
            break  # the plugin runs the hooks, or nobody could say, so none are written
        line = f"{real_command()} {command} {HOOK_MARK}"
        hooks.setdefault(event, []).append(
            {"hooks": [{"type": "command", "command": line, "timeout": seconds}]}
        )
    fresh = not hooks_have_ours(
        settings.get("hooks")
    )  # else an earlier install's record still holds
    was_empty = store_scope.empty_bits(settings.get("hooks"), settings.get("hooks") == {})
    if unknown:
        pass  # the hooks setting is left as it was
    elif hooks or settings.get("hooks") == {}:  # not left behind empty, unless it was the owner's
        settings["hooks"] = hooks
    else:
        settings.pop("hooks", None)
    db = connection.connect()  # a store that cannot be opened is found before any file changes
    try:
        if style_target:
            write_style(style_target, named, retry)
            settings["outputStyle"] = style.STYLE_NAME
            store_scope.record_style(db, os.path.realpath(named), made, was)
        if settings != before or style_target:  # nothing is created that nothing was put in
            write_settings(target, settings, folder, retry)
        if by_plugin and folder:
            take_out_session_copies(folder, target, retry)
        root = store_scope.add_scope(db, folder)
        if folder:
            store_scope.record_install(db, os.path.realpath(folder), root, was_empty, fresh=fresh)
    finally:
        db.close()
    from tabstop.hooks.guard import SELF
    from tabstop.ingest import reader

    reader.start(SELF)  # past sessions are read now, so the first session and command find them
    wrote = hooks_have_ours(settings.get("hooks"))
    if wrote and not by_plugin and not unknown:
        hooks_said = f"hooks in {text.printable(text.tilde(str(path)))}"
    elif settings != before and not wrote:
        hooks_said = f"hooks taken out of {text.printable(text.tilde(str(path)))}"
    else:
        hooks_said = ""
    screen = welcome(
        text.printable(text.tilde(str(path))),
        text.printable(text.tilde(str(paths.default_db_path().parent))),
        styler(emit.stdout()),
        text.printable(text.tilde(os.path.realpath(named))),
        [text.printable(text.tilde(tree)) for tree in projects.worktrees(root)],
        text.printable(text.tilde(root)),
        screen_width(),
        [*([] if codex_too else codex_items(codex)), *([STYLE_ROW] if status_style else [])],
        hooks_said=hooks_said,
        name=text.printable(projects.base_name(root)),
    )
    lines = screen.split("\n")
    hint = ""
    if not shutil.which("tabstop"):
        hint = f"tabstop is not a command in this terminal yet, so run it as {real_command()}"
    from tabstop.cli.settings import stale_hook_warning

    warning = stale_hook_warning(folder)
    plugin = [PLUGIN_ROW] if by_plugin else []
    if unknown:
        plugin = [
            coverage.could_not_ask(
                "Claude Code",
                answer.reason,
                f"tabstop install --hooks {command_path(named)}"
                if folder
                else "tabstop install --hooks <folder>",
            )
        ]
    emit.line(
        "\n".join([*lines, *plugin, *([hint] if hint else []), *([warning] if warning else [])])
    )


def codex_items(codex) -> list[tuple]:
    """The row that offers Codex, when it is there and nobody turned it on."""
    if not codex.found_hint() or os.environ.get("TABSTOP_NO_HINTS"):
        return []
    db = connection.connect()
    try:
        known = db.execute("SELECT 1 FROM codex_homes WHERE consented = 1").fetchone()
    finally:
        db.close()
    if known:
        return []
    home = text.tilde(codex.default_home())
    return [("codex", f"found at {home}. Read it with tabstop install --codex")]


def uninstalled_text(
    folder: str | None,
    others: list[dict],
    everything: bool = False,
    removed: bool = True,
    ignored: Sequence[str] = (),
) -> str:
    """Return what `tabstop uninstall` prints: what was turned off, what stays, what is on.
    `removed` is False when the folder had no install of its own to remove. `ignored` lists the
    folders the person shut out, which the every-project install never reads."""
    width, style = screen_width(), styler(emit.stdout())
    root = projects.project_root(folder) if folder else ""
    what = text.printable(text.tilde(root)) if folder else "every-project install"
    store = text.tilde(str(paths.default_db_path().parent))
    reads = "every project except ignored folders" if ignored else "all folders"
    if folder and everything and projects.is_ignored(root, list(ignored)):
        say = f"Tabstop still reads {reads}, and this one stays out because it is ignored."
    elif folder and everything:
        say = (
            f"Tabstop still reads {reads}. To keep this one out, "
            f"run tabstop ignore {command_path(root)}."
        )
    else:
        say = ""
    still = grid.wrapped(say, width) if say else []
    skipped = bool(folder and everything and projects.is_ignored(root, list(ignored)))
    if not others:
        done = f"Turned off for {what}." if folder else "Removed the every-project install."
        if not folder and not removed:
            done = "The every-project install was already off."
        if folder and not removed:
            done = (
                f"There is nothing to turn off for {what}, as it is ignored."
                if skipped
                else f"There is nothing to turn off for {what}, as the every-project install "
                "still covers it."
            )
        return "\n".join(
            grid.blocks(grid.wrapped(f"{done} Your notes stay in {store}", width), still)
        )
    names = [text.printable(text.tilde(entry["folder"])) for entry in others]
    items = [("kept", f"your notes stay in {store}"), *more_items("still on", names)]
    if folder and not removed:
        closing = ""  # the every-project install still covers it
    elif folder:
        closing = f"To turn it back on, run tabstop install {command_path(root)}."
    else:
        closing = f"To turn it off, run tabstop uninstall {command_path(others[0]['folder'])}."
    state = "turned off" if folder else ("removed" if removed else "already off")
    if folder and not removed:
        state = "ignored" if skipped else "still covered by the every-project install"
    top = grid.screen("uninstall", [what, state], items, "", width, style).split("\n")
    return "\n".join(grid.blocks(top, still, grid.wrapped(closing, width) if closing else []))


def was_on(folder: str, loaded: list[dict]) -> bool:
    """Whether uninstalling this folder turns anything off: any of its settings files holds
    Tabstop's hooks, or the store has it on, by itself or through the older every-project
    install."""
    for settings in loaded:
        hooks = settings.get("hooks", {})
        if without_ours(hooks) != hooks:
            return True
    if not paths.default_db_path().exists():
        return False
    db = connection.connect()
    try:
        everything = db.execute(
            "SELECT 1 FROM read_scope WHERE path = ?", (projects.EVERYTHING,)
        ).fetchone()
        return bool(everything or store_scope.scope_entries(db, folder))
    finally:
        db.close()


def git_tracks(target: Path) -> bool | None:
    """Whether git tracks this file in its own repository, with git's own environment variables
    left out so none can point it at another repository. A folder that is no repository does not
    track it. Any other trouble, such as git missing or a failed run, returns None, and the caller
    keeps the file."""
    try:
        done = gitrun.run(
            str(target.parent),
            "ls-files",
            "--error-unmatch",
            "--",
            target.name,
            timeout=10,
            check=False,
            extra_env={"LC_ALL": "C"},
        )
    except gitrun.NotRepository:
        return False
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 0:
        return True
    if done.returncode == 1:
        return False
    return None


def tracked_state(path: Path, target: Path) -> bool | None:
    """Git's answer for the style file as named and as resolved, so a committed link keeps its
    target too. True when either is tracked, None when git could not say about either."""
    answers = [git_tracks(one) for one in dict.fromkeys([path, target])]
    return True if True in answers else (None if None in answers else False)


def tracked_name(path: Path, target: Path) -> Path:
    """The one of the style file as named and as resolved that git tracks, so the note names what
    is tracked. The resolved file wins when both are, and a link alone is named as the link."""
    return target if path == target or git_tracks(target) else path


def drop_style(folder: str, settings: dict, retry: str) -> list[str]:
    """Take the status style off. The file goes only when install wrote it and its text is
    unchanged, so a committed file stays. `outputStyle` changes only when install recorded
    changing it and it still names the style, back to what it held before; with no record, or
    when it was already chosen, it stays. An edited file stays. Return what to say."""
    db = connection.connect()
    try:
        record = store_scope.style_record(db, folder)
    finally:
        db.close()
    wrote = bool(record and record[0])
    path = style.style_path(folder)
    target = Path(os.path.realpath(path))
    if not is_inside(str(target), os.path.realpath(folder)):
        return []  # a link out of the folder is never Tabstop's to remove
    ours, named = style.is_ours(target), settings.get("outputStyle") == style.STYLE_NAME
    if ours is False:
        shown = text.printable(text.tilde(str(target)))
        still = " and replies here still use it" if named else ""
        return [f"{shown} has your own edits, so it was kept{still}."]
    kept = ""
    tracked = tracked_state(path, target) if ours and wrote else False
    if tracked is not False:
        wrote = False  # a file the user committed is theirs now, and one git cannot vouch for stays
        shown = text.printable(text.tilde(str(tracked_name(path, target) if tracked else target)))
        kept = (
            f"{shown} is tracked by git, so it was kept."
            if tracked
            else f"Git could not say whether {shown} is tracked, so it was kept."
        )
    if ours and wrote:
        refuse_new_link(target, folder, retry)
        target.unlink(missing_ok=True)  # another uninstall may have removed it since the look
        with contextlib.suppress(OSError):  # only when nothing else is in it
            target.parent.rmdir()
    changed = False
    if named and record and record[1] != store_scope.STYLE_OURS:  # else it was not install's doing
        if record[1] == store_scope.STYLE_DEFAULT:
            settings["outputStyle"] = "default"
        elif record[1] == store_scope.STYLE_NULL:
            settings["outputStyle"] = None
        else:
            settings.pop("outputStyle")
        changed = True
    said = ["The status reply style is off."] if (ours and wrote) or changed else []
    return [*said, *([kept] if kept else [])]


def legacy_hook_folders(root: str) -> list[str]:
    """Folders inside a project whose settings hold Tabstop's hooks, for a project turned on before
    install kept a record of where it wrote. The look covers the whole project and its linked
    worktrees, which git's own pointer files name, so none is guessed. A worktree whose pointer is
    gone is not found. It skips folders that are not the user's own work and other repositories, and
    reads only each `.claude/settings.local.json`."""
    skipped = {".git", "node_modules", ".venv", "venv", "__pycache__", ".tox"}
    found: list[str] = []
    bases = [root, *projects.worktrees(root)]  # linked worktrees, from the pointers git keeps
    for here, names, _ in (step for base in bases for step in os.walk(base)):
        names[:] = [one for one in names if one not in skipped]
        if here not in bases and os.path.exists(os.path.join(here, ".git")):
            names[:] = []  # another repository inside this one has a project of its own
            continue
        settings = Path(here) / ".claude" / "settings.local.json"
        try:
            if (
                settings.stat().st_size < 1_000_000
                and HOOK_MARK in settings.read_text()
                and projects.project_root(here) == root  # not another repository inside this one
            ):
                found.append(here)
        except (OSError, UnicodeDecodeError):
            continue
    return list(dict.fromkeys(found))


def uninstall_targets(folder: str) -> tuple[list[str], dict[str, list[str]]]:
    """The folders whose settings this uninstall cleans, and those that had an empty `hooks`
    setting before install, with the events that were empty lists. Each folder install changed
    for the project is one, as is the folder
    named, whose own settings may hold hooks an older install wrote, and for a project with no
    record, every folder in the project that holds Tabstop's hooks, since a project can hold both
    an older install and a newer one."""
    root = projects.project_root(folder)
    db = connection.connect()  # a store that cannot be opened is found before any change
    try:
        recorded = store_scope.install_folders(db, folder)
        empty = {
            one: store_scope.had_empty_events(db, one)
            for one in recorded
            if store_scope.had_empty_hooks(db, one) or store_scope.had_empty_events(db, one)
        }
    finally:
        db.close()
    recorded = [*recorded, *legacy_hook_folders(root)]
    return list(dict.fromkeys([*recorded, os.path.realpath(folder)])), empty


def keep_scope_screen(folder: str, hooks_removed: bool) -> None:
    """Say what `uninstall --hooks-only` did: the settings hooks went, the project stays on."""
    if not folder:  # the user-level settings: reading stays as it is
        done = (
            "Removed Tabstop's hooks from your Claude Code settings."
            if hooks_removed
            else "Your Claude Code settings held no Tabstop hooks, so nothing changed."
        )
        emit.line(
            "\n".join(
                grid.wrapped(
                    f"{done} Tabstop still reads what you turned on, so a plugin's hooks keep "
                    f"working. To turn it off, run tabstop uninstall --global.",
                    screen_width(),
                )
            )
        )
        return
    shown = text.printable(text.tilde(os.path.realpath(folder)))
    done = (
        f"Removed Tabstop's hooks from the settings of {shown}."
        if hooks_removed
        else f"The settings of {shown} held no Tabstop hooks, so nothing changed."
    )
    emit.line(
        "\n".join(
            grid.wrapped(
                f"{done} Tabstop still reads this project, so a plugin's hooks keep working. "
                f"To turn it off, run tabstop uninstall {command_path(folder)}.",
                screen_width(),
            )
        )
    )


def confirmed_removal(loaded: list) -> bool:
    """Show each settings file that holds Tabstop's hooks, with the hooks, and take a yes before
    `uninstall --hooks-only` changes any of them. Only a y or yes answers it, and no answer is a
    no. With no hook of Tabstop's anywhere there is nothing to ask."""
    shown = []
    for _, target, settings in loaded:
        found = []
        for event, groups in settings.get("hooks", {}).items():
            for group in groups if isinstance(groups, list) else []:
                inner = group.get("hooks") if isinstance(group, dict) else None
                for one in inner if isinstance(inner, list) else []:
                    line = str(one.get("command", "")) if isinstance(one, dict) else ""
                    if line.endswith(HOOK_MARKS):
                        found.append((event, line))
        if found:
            shown.append(f"{text.printable(text.home_path(str(target)))} holds")
            shown += [f"  {event}  {text.printable(command)}" for event, command in found]
    if not shown:
        return True
    emit.line("\n".join(shown))
    try:
        answer = emit.ask("Remove only these Tabstop hooks? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() in ("y", "yes"):
        return True
    emit.line()
    emit.line("Nothing was changed.")
    return False


def uninstall(folder: str | None, hooks_only: bool = False) -> None:  # noqa: C901,PLR0912,PLR0915 - one linear walk over the settings folders, split would hide the order
    """Remove only Tabstop's hooks, from every settings file install changed for the project.
    Notes stay until the user deletes them."""
    retry = f"tabstop uninstall {command_path(folder)}" if folder else "tabstop uninstall --global"
    empty: dict[Any, list[str]] = {}
    places: list[str | None]
    if folder:
        found_places, empty = uninstall_targets(folder)
        places = [*found_places]
        if hooks_only:  # only the named folder's own files, never another folder of the project
            places = [os.path.realpath(folder)]
            empty = {one: events for one, events in empty.items() if one in places}
    else:
        places = [None]
        connection.connect().close()  # a store that cannot be opened is found before any change
    loaded = []
    for place in places:
        # --hooks-only also takes out the hooks an older install or a person put in the folder's
        # shared settings, which the plugin's hooks would otherwise answer beside
        shared = [Path(place) / ".claude" / "settings.json"] if place and hooks_only else []
        for path in [settings_path(place), *shared]:
            target = refuse_outside_link(path, place, retry) if place else path
            named = place == os.path.realpath(folder or "")
            if place and (path in shared or not named) and not target.exists():
                continue  # a file install changed that is gone has nothing to take out
            loaded.append((place, target, read_settings(target, retry, strict=False)))
    if folder and not was_on(folder, [settings for _, _, settings in loaded]):
        shown = text.printable(text.tilde(projects.project_root(folder)))
        fail(
            f"Tabstop was not on for {shown}, so nothing changed",
            "To see the folders that are on, run tabstop folders.",
        )
    if hooks_only and not confirmed_removal(loaded):
        return
    hooks_removed, said = False, []
    for place, target, settings in loaded:
        hooks_removed |= without_ours(settings.get("hooks", {})) != settings.get("hooks", {})
        original = json.loads(json.dumps(settings))
        said += drop_style(place, settings, retry) if place and not hooks_only else []
        before = settings.get("hooks", {})
        hooks = without_ours(before)
        # only the file install changed (the local one) gets its empty events back, never a
        # shared settings.json
        own = target.name == settings_path(place).name if place else True
        own_empty = empty.get(place, []) if own else []
        if hooks != before:  # a file with none of Tabstop's hooks keeps its hooks as they are
            for event in own_empty:
                hooks.setdefault(event, [])  # an event that was an empty list comes back
            if hooks or (own and place in empty):
                settings["hooks"] = hooks
            else:
                settings.pop("hooks", None)
        if target.exists() and settings != original:
            write_settings(target, settings, place, retry)
    if hooks_only:
        keep_scope_screen(folder or "", hooks_removed)
        return
    db = connection.connect()
    try:
        if folder:
            removed = hooks_removed or bool(store_scope.scope_entries(db, folder))
        else:
            removed = hooks_removed or folders_module.everything_on(db)
        store_scope.remove_scope(db, folder)
        for place in places:
            if place:
                store_scope.forget_style(db, place)
        others = installed(db)
        everything = bool(
            db.execute("SELECT 1 FROM read_scope WHERE path = ?", (projects.EVERYTHING,)).fetchone()
        )
        ignored = store_scope.ignored_paths(db)
    finally:
        db.close()
    screen = uninstalled_text(folder, others, everything, removed, ignored)
    notes = ["\n".join(grid.wrapped(line, screen_width())) for line in dict.fromkeys(said)]
    body, gap, closing = screen.rpartition("\n\n")
    if notes and gap:  # the notes go before the last paragraph, which says what to do next
        screen = "\n\n".join([body, *notes, closing])
    elif notes:
        screen = "\n\n".join([screen, *notes])
    emit.line(screen)


def switch(command: str, options) -> None:  # noqa: PLR0912 - one linear walk, split would hide the order
    """Turn Tabstop on or off for one explicit folder, refusing what the user cannot mean."""
    folders = list(options.folder or [])
    if options.codex and not (folders or options.here or getattr(options, "everywhere", False)):
        if command == "install":
            install_codex(force_hooks=getattr(options, "hooks", False))
        else:
            uninstall_codex()
        return
    if command == "uninstall" and options.hooks_only and options.codex:
        fail(
            "The --hooks-only option goes with one folder or --global alone",
            "Run tabstop uninstall --hooks-only <folder>.",
        )
    if command == "uninstall" and options.everywhere:
        if folders or options.here:
            fail("The --global option takes no folder", "Run tabstop uninstall --global.")
        uninstall(None, options.hooks_only)
        if options.codex:  # --global and --codex together do both, the older install first
            emit.line()  # a blank line, so the two screens read as two
            uninstall_codex()
        return
    if len(folders) > 1:
        fail(
            "Give Tabstop one folder at a time",
            f"For example, run tabstop {command} ~/projects/shop.",
        )
    folder = os.getcwd() if options.here else (folders[0] if folders else "")
    if not folder:
        verb = "on" if command == "install" else "off"
        emit.line(
            f"Turns Tabstop {verb} for one project folder.\n  tabstop {command} .\n  tabstop "
            f"{command} ~/path/to/project",
            file=emit.stderr(),
        )
        sys.exit(2)
    reason = refuse_target(
        folder, bool(os.environ.get("TABSTOP_DB")), uninstalling=command == "uninstall"
    )
    if reason:
        fail(reason, f"Check the path, then run tabstop {command} <folder>.")
    kept_out = ignored_folder(folder) if command == "install" else ""
    if kept_out:
        fail(
            f"Tabstop keeps {text.printable(text.tilde(kept_out))} out, because you ignored it",
            "Ignoring has no undo, so turn Tabstop on for another folder.",
        )
    if command == "install":
        install(
            folder,
            options.status_style,
            codex_too=options.codex,
            force_hooks=getattr(options, "hooks", False),
        )
    else:
        uninstall(folder, getattr(options, "hooks_only", False))
    if options.codex:  # a folder and --codex together do both, the folder first
        emit.line()  # a blank line, so the two screens read as two
        if command == "install":
            install_codex(folder_too=True, force_hooks=getattr(options, "hooks", False))
        else:
            uninstall_codex()

"""How a folder is covered by Tabstop's hooks, and by how many sources.

There is one function per tool, `claude_state` and `codex_state`, and install, status and folders
use it. A state is `NONE`, `PLUGIN`, `SETTINGS` or `BOTH`. The plugin counts only when the tool
lists our own `tabstop@tabstop` (Claude Code) or `tabstop` from the `tabstop` marketplace (Codex),
enabled, and in Claude Code just for the folders it is on for: user scope, or the project it was
added to. The settings side is read from the settings files that can hold our hooks.
"""

import os
from pathlib import Path

from tabstop.cli import plugins
from tabstop.core import jsontext
from tabstop.core.projects import hooks_have_ours, is_inside

NONE, PLUGIN, SETTINGS, BOTH = "none", "plugin", "settings", "both"
PLUGIN_ID = "tabstop@tabstop"
MARKETPLACE = "tabstop"


def state(plugin: bool, settings: bool) -> str:
    return {(False, False): NONE, (True, False): PLUGIN, (False, True): SETTINGS}.get(
        (plugin, settings), BOTH
    )


def claude_plugin_covers(folder: str) -> bool:
    """Whether `claude plugin list --json`, asked from the folder, shows our plugin on for it."""
    listed = plugins.listing(["claude", "plugin", "list", "--json"], folder)
    real = os.path.realpath(folder) if folder else ""
    for one in listed if isinstance(listed, list) else []:
        ours = isinstance(one, dict) and one.get("id") == PLUGIN_ID
        if not (ours and one.get("enabled") is True):
            continue
        if one.get("scope") in ("user", "managed"):  # an unknown shape is not coverage
            return True
        where = one.get("projectPath")
        if one.get("projectEnabled") is True or (
            isinstance(where, str) and real and is_inside(real, os.path.realpath(where))
        ):
            return True
    return False


def codex_plugin_covers() -> bool:
    """Whether `codex plugin list --json` shows our plugin installed and enabled."""
    listed = plugins.listing(["codex", "plugin", "list", "--json"])
    installed = listed.get("installed") if isinstance(listed, dict) else None
    return isinstance(installed, list) and any(
        isinstance(one, dict)
        and one.get("enabled") is True
        and one.get("name") == MARKETPLACE
        and one.get("marketplaceName") == MARKETPLACE
        for one in installed
    )


def settings_files(folder: str | None, stray: bool = False) -> list[Path]:
    """The Claude Code settings files, of the folder and the user, that hold a Tabstop hook (any
    program's when `stray` is false, only another program's when it is true)."""
    from tabstop.cli.settings import stale_hook_files

    return stale_hook_files(folder, not stray)


def claude_state(folder: str | None) -> str:
    """The state of a folder in Claude Code. The plugin is asked only when a settings file holds
    our hooks or when the answer is needed for `NONE`, and then once per run."""
    on = claude_plugin_covers(folder or "")
    return state(on, bool(settings_files(folder)))


def codex_hooks_have_ours(home: str) -> bool:
    path = Path(home) / "hooks.json"
    try:
        hooks = jsontext.loads(path.read_text()).get("hooks")
    except (OSError, ValueError, AttributeError, TypeError):
        return False
    return hooks_have_ours(hooks)


def codex_state(home: str) -> str:
    return state(codex_plugin_covers(), codex_hooks_have_ours(home))


def lines(folder: str, project_on: bool, codex_on: str | None) -> list[str]:
    """The plain lines status prints about coverage: nothing when each tool has one source. A
    project that is on and has none says so and names the install. `codex_on` is the Codex home
    when it is on, else None. Two sources in Claude Code are named by file in `settings`."""
    out = []
    if project_on and claude_state(folder) == NONE:
        shown = os.path.realpath(folder)
        out.append(
            f"Tabstop is on for {shown} but no hooks cover it, since the plugin is not on here and "
            f"no settings file holds them. To add them, run tabstop install {shown}."
        )
    if codex_on:
        found = codex_state(codex_on)
        if found == BOTH:
            out.append(
                "Codex's hooks.json holds Tabstop's hooks beside the Codex plugin, so a call can "
                "answer twice. To remove them, run tabstop install --codex."
            )
        elif found == NONE:
            out.append(
                "Tabstop reads Codex but no hooks cover it, since the plugin is not on and "
                "hooks.json holds none. To add them, run tabstop install --codex."
            )
    return out

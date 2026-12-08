"""How a folder is covered by Tabstop's hooks, and by how many sources.

There is one function per tool, `claude_state` and `codex_state`, and install, status and folders
use it. A state is `NONE`, `PLUGIN`, `SETTINGS` or `BOTH`. The plugin counts only when the tool
lists our own `tabstop@tabstop` (Claude Code) or `tabstop` from the `tabstop` marketplace (Codex),
enabled, and in Claude Code just for the folders it is on for: user scope, or the project it was
added to. The settings side is read from the settings files that can hold our hooks.
"""

import os
from pathlib import Path
from typing import NamedTuple

from tabstop.cli import plugins
from tabstop.core import jsontext
from tabstop.core.projects import claude_home, hooks_have_ours, is_inside

NONE, PLUGIN, SETTINGS, BOTH = "none", "plugin", "settings", "both"
PLUGIN_ID = "tabstop@tabstop"
MARKETPLACE = "tabstop"


ON, OFF, UNKNOWN = "on", "off", "unknown"


class Plugin(NamedTuple):
    """Whether the plugin covers a folder: `ON`, `OFF`, or `UNKNOWN` with the reason the tool
    could not be asked. Unknown is never read as off."""

    state: str
    reason: str = ""


def state(plugin: bool, settings: bool) -> str:
    return {(False, False): NONE, (True, False): PLUGIN, (False, True): SETTINGS}.get(
        (plugin, settings), BOTH
    )


def claude_plugin(folder: str) -> Plugin:
    """Whether `claude plugin list --json`, asked from the folder in the config folder Tabstop
    reads, shows our plugin on for it."""
    asked = plugins.listing(
        ["claude", "plugin", "list", "--json"],
        folder or None,
        {"CLAUDE_CONFIG_DIR": str(claude_home())},
    )
    if asked.reason:
        return Plugin(UNKNOWN, asked.reason)
    listed = asked.data
    if not isinstance(listed, list):
        return Plugin(UNKNOWN, "claude plugin list did not print a list")
    real = os.path.realpath(folder) if folder else ""
    for one in listed:
        ours = isinstance(one, dict) and one.get("id") == PLUGIN_ID
        if not (ours and one.get("enabled") is True):
            continue
        scope = one.get("scope")
        if scope in ("user", "managed"):
            return Plugin(ON)
        if scope not in ("project", "local"):  # a shape Tabstop does not know is not a guess
            return Plugin(UNKNOWN, "claude listed the plugin with a scope Tabstop does not know")
        where = one.get("projectPath")
        if one.get("projectEnabled") is True or (
            isinstance(where, str) and real and is_inside(real, os.path.realpath(where))
        ):
            return Plugin(ON)
    return Plugin(OFF)


def codex_plugin(home: str) -> Plugin:
    """Whether `codex plugin list --json`, run in exactly the Codex home Tabstop selected, shows
    our plugin installed and enabled."""
    asked = plugins.listing(["codex", "plugin", "list", "--json"], None, {"CODEX_HOME": home})
    if asked.reason:
        return Plugin(UNKNOWN, asked.reason)
    listed = asked.data
    installed = listed.get("installed") if isinstance(listed, dict) else None
    if not isinstance(installed, list):
        return Plugin(UNKNOWN, "codex plugin list did not print the installed plugins")
    found = any(
        isinstance(one, dict)
        and one.get("enabled") is True
        and one.get("name") == MARKETPLACE
        and one.get("marketplaceName") == MARKETPLACE
        for one in installed
    )
    return Plugin(ON if found else OFF)


def settings_files(folder: str | None, stray: bool = False) -> list[Path]:
    """The Claude Code settings files, of the folder and the user, that hold a Tabstop hook (any
    program's when `stray` is false, only another program's when it is true)."""
    from tabstop.cli.settings import stale_hook_files

    return stale_hook_files(folder, not stray)


def claude_state(folder: str | None) -> str:
    """The state of a folder in Claude Code, or `UNKNOWN` when the plugin could not be asked."""
    answer = claude_plugin(folder or "")
    if answer.state == UNKNOWN:
        return UNKNOWN
    return state(answer.state == ON, bool(settings_files(folder)))


def codex_hooks_have_ours(home: str) -> bool:
    path = Path(home) / "hooks.json"
    try:
        hooks = jsontext.loads(path.read_text()).get("hooks")
    except (OSError, ValueError, AttributeError, TypeError):
        return False
    return hooks_have_ours(hooks)


def codex_state(home: str) -> str:
    answer = codex_plugin(home)
    if answer.state == UNKNOWN:
        return UNKNOWN
    return state(answer.state == ON, codex_hooks_have_ours(home))


def lines(folder: str, project_on: bool, codex_on: str | None) -> list[str]:
    """The plain lines status prints about coverage: nothing when each tool has one source. A
    project that is on and has none says so and names the install, and a tool that could not be
    asked says so, never a warning or silence. `codex_on` is the Codex home when it is on. Two
    sources in Claude Code are named by file in `settings`."""
    out = []
    shown = os.path.realpath(folder)
    if project_on or settings_files(folder):
        found = claude_state(folder)
        if found == UNKNOWN:
            out.append(could_not_check("Claude Code", claude_plugin(folder).reason))
        elif project_on and found == NONE:
            out.append(
                f"Tabstop is on for {shown} but no hooks cover it, since the plugin is not on here "
                f"and no settings file holds them. To add them, run tabstop install {shown}."
            )
    if codex_on:
        found = codex_state(codex_on)
        if found == UNKNOWN:
            out.append(could_not_check("Codex", codex_plugin(codex_on).reason))
        elif found == BOTH:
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


def could_not_check(tool: str, reason: str) -> str:
    return (
        f"Tabstop could not check whether the Tabstop plugin is on in {tool} because {reason}, "
        f"so it cannot say whether hooks cover this project."
    )


def could_not_ask(tool: str, reason: str, fix: str) -> str:
    """The one line install prints when the tool cannot be asked and no hooks were written."""
    return (
        f"Tabstop could not ask {tool} whether the Tabstop plugin is on because {reason}, "
        f"so it wrote no hooks. To add them anyway, run {fix}."
    )

"""Whether the Tabstop Claude Code plugin is turned on, so its hooks and the ones in settings never
both run. Claude Code merges the hooks of a plugin with those in settings, and a handler present in
both runs twice, so the settings copy stands down while the plugin is on.

Only the files Claude Code reads for the plugin's `enabledPlugins` are looked at: the user's
settings and the working folder's own two settings files. Nothing is written."""

import json
import os
from pathlib import Path

from tabstop.core.projects import claude_home

PLUGIN_ID = "tabstop@tabstop"
VIA = "TABSTOP_VIA"  # the plugin's hook commands set this to "plugin", and settings hooks do not


def enabled_in(path: Path) -> bool:
    """True only when this file says the plugin is on. A missing, unreadable or odd file says no."""
    try:
        listed = json.loads(path.read_text()).get("enabledPlugins")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(listed, dict) and listed.get(PLUGIN_ID) is True


def settings_files(folder: str | None = None) -> list[Path]:
    where = Path(folder or os.getcwd())
    return [
        claude_home() / "settings.json",
        where / ".claude" / "settings.json",
        where / ".claude" / "settings.local.json",
    ]


def is_on(folder: str | None = None) -> bool:
    """Whether the plugin is enabled for this folder, in the user's or the folder's settings."""
    try:
        return any(enabled_in(path) for path in settings_files(folder))
    except OSError:
        return False


def settings_copy_stands_down() -> bool:
    """True for a hook that settings started, not the plugin, while the plugin is on."""
    return os.environ.get(VIA) != "plugin" and is_on()

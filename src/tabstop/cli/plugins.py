"""Whether Tabstop's plugin is on in Claude Code or in Codex, asked of the tool itself.

Neither tool runs one hook once when a plugin and a settings file hold it: Claude Code keeps a
plugin's copy of a handler apart from the settings copy (hooks reference, "Hook handler fields"),
and Codex runs matching hooks from every file. So a project has one source of hooks, and install
asks the tool which it is. The question is the tool's own list command, never a settings file,
which cannot tell every way a plugin is loaded.
"""

import json
import shutil
import subprocess

PLUGIN = "tabstop"
ASK_SECONDS = 10


def ask(command: list[str]) -> object:
    """The JSON a list command prints, or None when the tool is missing, fails or is slow."""
    if not shutil.which(command[0]):
        return None
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=ASK_SECONDS,
            check=False,
        )
        return json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def claude_plugin_on() -> bool:
    """True when `claude plugin list --json` shows the Tabstop plugin enabled."""
    listed = ask(["claude", "plugin", "list", "--json"])
    return isinstance(listed, list) and any(
        isinstance(one, dict)
        and one.get("enabled") is True
        and str(one.get("id", "")).split("@")[0] == PLUGIN
        for one in listed
    )


def codex_plugin_on() -> bool:
    """True when `codex plugin list --json` shows the Tabstop plugin installed and enabled."""
    listed = ask(["codex", "plugin", "list", "--json"])
    installed = listed.get("installed") if isinstance(listed, dict) else None
    return isinstance(installed, list) and any(
        isinstance(one, dict) and one.get("enabled") is True and one.get("name") == PLUGIN
        for one in installed
    )

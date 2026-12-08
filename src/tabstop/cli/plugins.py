"""What Claude Code and Codex say about the Tabstop plugin, asked of the tools themselves.

Neither tool runs one hook once when a plugin and a settings file hold it: Claude Code keeps a
plugin's copy of a handler apart from the settings copy (hooks reference, "Hook handler fields"),
and Codex runs matching hooks from every file. So a project has one source of hooks, and the
answer comes from the tool's own list command, never from a settings file, which cannot tell every
way a plugin is loaded. The list is asked once per run. `cli/coverage.py` turns it into the state
of one folder.
"""

import json
import shutil
import subprocess

ASK_SECONDS = 5
_asked: dict[tuple, object] = {}


def ask(command: list[str], cwd: str | None = None) -> object:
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
            cwd=cwd,
        )
        return json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def listing(command: list[str], cwd: str | None = None) -> object:
    """`ask`, remembered for the rest of this run, so status asks each tool once. Claude Code's
    answer depends on the folder it runs in, so the folder is part of the key."""
    key = (*command, cwd)
    if key not in _asked:
        _asked[key] = ask(command, cwd)
    return _asked[key]


def forget() -> None:
    """Drop what was asked, for a run that asks again (tests)."""
    _asked.clear()

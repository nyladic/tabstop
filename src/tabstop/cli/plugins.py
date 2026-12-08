"""What Claude Code and Codex say about the Tabstop plugin, asked of the tools themselves.

Neither tool runs one hook once when a plugin and a settings file hold it: Claude Code keeps a
plugin's copy of a handler apart from the settings copy (hooks reference, "Hook handler fields"),
and Codex runs matching hooks from every file. So a project has one source of hooks, and the
answer comes from the tool's own list command, never from a settings file, which cannot tell every
way a plugin is loaded. The answer is on, off or unknown, and a tool that cannot be asked is
unknown, never off. The list is asked once per run. `cli/coverage.py` turns it into the state of
one folder.
"""

import json
import os
import shutil
import subprocess
from typing import NamedTuple

ASK_SECONDS = 5
_asked: dict[tuple, "Asked"] = {}


class Asked(NamedTuple):
    """What a list command said. A reason means the tool could not be asked, and it says why in
    plain words, so no caller can mistake that for an answer. It is a value, not an exception, so
    no error text is ever read."""

    data: object
    reason: str = ""


def ask(  # noqa: PLR0911 - one return for each way the tool cannot be asked
    command: list[str], cwd: str | None = None, env: dict | None = None
) -> Asked:
    """The JSON a list command prints, or the reason it could not be asked: the tool is missing,
    fails, is slow or prints something else."""
    tool = command[0]
    if not shutil.which(tool):
        return Asked(None, f"{tool} is not on the PATH")
    if cwd and not os.path.isdir(cwd):
        return Asked(None, "the folder is gone")
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=ASK_SECONDS,
            check=False,
            cwd=cwd,
            env={**os.environ, **env} if env else None,
        )
    except subprocess.TimeoutExpired:
        return Asked(None, f"{tool} did not answer in {ASK_SECONDS} seconds")
    except (OSError, subprocess.SubprocessError):
        return Asked(None, f"{tool} could not be started")
    if done.returncode != 0:
        return Asked(None, f"{tool} plugin list failed with exit code {done.returncode}")
    try:
        return Asked(json.loads(done.stdout))
    except ValueError:
        return Asked(None, f"{tool} plugin list did not print JSON")


def listing(command: list[str], cwd: str | None = None, env: dict | None = None) -> Asked:
    """`ask`, remembered for the rest of this run (answer or reason), so status asks each tool
    once. The folder and the home the tool runs in are part of the key, since the answer depends
    on them."""
    key = (tuple(command), cwd, tuple(sorted((env or {}).items())))
    if key not in _asked:
        _asked[key] = ask(command, cwd, env)
    return _asked[key]


def forget() -> None:
    """Drop what was asked, for a run that asks again (tests)."""
    _asked.clear()

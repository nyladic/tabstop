"""One answer for one hook call, however many copies of the hook Claude Code started.

Claude Code runs the hooks of a plugin and the hooks in settings side by side, and gives a hook no
way to tell where it came from, so the same hook can start twice for one event (its hooks
reference, "Hook handler fields"). Each copy is told the same session_id, and a prompt's events
the same prompt_id (Codex sends it as turn_id). A copy takes a claim named by those fields, the
event and the store, as a file made with O_EXCL, which only one process can make. The copy that
makes it runs, and the rest stay silent. No settings file is read, so it holds for the plugin,
settings hooks, and a plugin loaded by --plugin-dir.

A session starts again with the same session_id on resume and compact, and a person can resume it
again a few seconds later, so a start claim holds only START_WINDOW seconds, which is longer than
the copies of one call take to start and shorter than two resumes. Prompt and stop claims name a
prompt that cannot come twice, so they hold WINDOW seconds. The claim's name carries the number of
its window since the epoch, and a copy also looks at the claim of the window before, so copies
that straddle a boundary still find each other and no claim is ever removed while a copy is
deciding. The copies of one event are not told apart by their parent process, because Claude Code
starts each hook command through a shell of its own, so the plugin's copy and the settings copy
need not share a parent. Anything that goes wrong in here means the hook runs, never that it is
lost.
"""

import hashlib
import json
import os
import time
from pathlib import Path
from typing import cast

WINDOW = 60  # seconds a prompt or stop claim holds: one prompt_id never comes twice
START_WINDOW = 5  # seconds a start claim holds: copies of one call start within a second or two
NEEDS_PROMPT = ("prompt", "stop")  # without a prompt_id two prompts could look alike, so no claim


def store() -> Path:
    from tabstop.store.paths import default_db_path

    return default_db_path()


def folder() -> Path:
    """Beside the store, so a scratch store gets scratch claims."""
    return store().parent / "claims"


def name(command: str, stdin: str, number: int = 0) -> str | None:
    """The claim's file name for this call in window `number`, or None when the input does not
    identify it."""
    given = json.loads(stdin)
    if not isinstance(given, dict):
        return None
    fields = [given.get(key) for key in ("session_id", "prompt_id", "source", "agent_id")]
    session, prompt, source, agent = (v if isinstance(v, str) else "" for v in fields)
    if not prompt and isinstance(given.get("turn_id"), str):  # Codex's name for the same thing
        prompt = given["turn_id"]
    if not session or (command in NEEDS_PROMPT and not prompt):
        return None
    parts = [command, session, prompt, source, agent, os.fspath(store()), str(number)]
    if command == "stop":
        # A reply the Stop hook sent back to the agent ends again in the same turn, so the turn
        # alone cannot name this Stop. What the agent said at the end does, and so does the flag
        # that says it is a continuation.
        last, again = given.get("last_assistant_message"), given.get("stop_hook_active")
        parts += [json.dumps([last if isinstance(last, str) else "", bool(again)])]
    joined = "\0".join(parts)
    return hashlib.sha256(joined.encode()).hexdigest()[:32]


def window(command: str) -> int:
    return START_WINDOW if command == "hook" else WINDOW


def forget_old(where: Path, now: float) -> None:
    """Remove claims past the window, or stamped that far ahead of now (the clock stepped back), so
    the folder stays a handful of files."""
    for entry in os.scandir(where):
        try:
            if abs(now - entry.stat().st_mtime) >= WINDOW:
                os.unlink(entry.path)
        except OSError:
            continue


def duplicate(
    command: str, stdin: str, where: Path | None = None, now: float | None = None
) -> bool:
    """True when another copy already took this call, so this one stays silent."""
    try:
        if name(command, stdin) is None:
            return False
        where = where or folder()
        now = time.time() if now is None else now
        where.mkdir(mode=0o700, parents=True, exist_ok=True)
        forget_old(where, now)
        span = window(command)
        number = int(now // span)
        made = where / cast(str, name(command, stdin, number))
        before = where / cast(str, name(command, stdin, number - 1))
        if before.exists() and now - before.stat().st_mtime < span:
            return True  # a claim of the window before, still fresh
    except Exception:  # not JSON, no folder, a full disk: run the hook
        return False
    try:
        os.close(os.open(made, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        os.utime(made, (now, now))
    except FileExistsError:
        return True
    except OSError:
        pass
    return False

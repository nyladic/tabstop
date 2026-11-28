"""The hook's hard limit: a watchdog that answers once, and a guard on the database."""

import json
import os
import threading
import time
from pathlib import Path

from tabstop.cli import emit

leave = os._exit
PACKAGE = Path(__file__).resolve().parent.parent
LAUNCHER = PACKAGE.parent.parent / "tabstop.py"
SELF = LAUNCHER if LAUNCHER.is_file() else PACKAGE / "__main__.py"

# The fixed sentences a failing hook prints: no stored text, path or exception text.
FAILED_SESSION = "Tabstop could not load this project's notes. To see them, run tabstop status."
NEWER_STORE_SESSION = (
    "Tabstop could not load this project's notes. Run tabstop in a terminal to see why."
)
FAILED_PROMPT = "Tabstop could not check for changes."


class Watchdog:
    """Leave with a one-line answer if the hook is still blocked at the hard limit, for blocking
    calls no deadline reaches.
    """

    def __init__(self, seconds: float, event: str, said: str):
        self.line = json.dumps(
            {"hookSpecificOutput": {"hookEventName": event, "additionalContext": said}}
        )
        from tabstop.hooks import entry

        if not entry.ACTIVE:
            entry.reopen()  # a hook run outside the dispatcher starts with the claim open
        self.timer = threading.Timer(seconds, self.fire)
        self.timer.daemon = True

    def fire(self) -> None:
        from tabstop.hooks import entry

        if entry.claim():
            entry.write_now(
                self.line + "\n"
            )  # never blocks: a full pipe loses the sentence, not the exit
        leave(0)

    def say(self, line: str) -> None:
        """Print the answer unless the watchdog is already giving its own."""
        from tabstop.hooks import entry

        if entry.claim():
            emit.line(line, flush=True)
        self.timer.cancel()


def limit_queries(db, hard: float) -> None:
    """Stop any query running past the hard limit, and wait on locks only for the time left."""
    db.set_progress_handler(lambda: 1 if time.monotonic() > hard else 0, 10000)
    db.execute(f"PRAGMA busy_timeout = {max(1, int((hard - time.monotonic()) * 1000))}")


def proof_line(db, project: str, window: tuple[int, int] | None = None) -> str:
    """The one line saying whether tests ran after the last edit, or "" when there is none to say.

    Hooks never fail: the import, the read and the formatting all sit inside this guard, so any
    failure (a query past its deadline too) drops this line and leaves the rest of the context.
    With a window (cursor, top], only a change inside it speaks.
    """
    try:
        from tabstop.core import proof

        found = proof.read(db, project, window)
        if window is not None and not found.changed:
            return ""
        return proof.card_line(found)
    except Exception:
        return ""


def hook_json(event: str, context: str) -> str:
    """Format the one answer in the form Claude Code reads."""
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}
    )

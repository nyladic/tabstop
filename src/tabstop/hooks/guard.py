"""The hook's hard limit: a watchdog that answers once, and a guard on the database."""

import contextlib
import json
import os
import sys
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

    def say(self, line: str) -> bool:
        """Print the answer unless the watchdog is already giving its own. Returns whether this
        call printed it: only then may the caller record the answer as delivered."""
        from tabstop.hooks import entry

        try:
            if entry.claim():
                emit.line(line, flush=True)
                return True
            return False
        finally:
            self.timer.cancel()

    def hold(self) -> bool:
        """Take the claim without printing, for an answer that is empty on purpose. True means the
        watchdog can no longer print its own sentence for this answer, so the caller may record the
        empty answer as delivered; False means the watchdog already spoke."""
        from tabstop.hooks import entry

        return entry.claim()

    def disarm(self) -> None:
        """Cancel the watchdog. It never waits for the thread: the process ends by os._exit."""
        self.timer.cancel()


def limit_queries(db, hard: float) -> None:
    """Stop any query running past the hard limit, and wait on locks only for the time left."""
    db.set_progress_handler(lambda: 1 if time.monotonic() > hard else 0, 10000)
    db.execute(f"PRAGMA busy_timeout = {max(1, int((hard - time.monotonic()) * 1000))}")


def proof_line(
    db, project: str, window: tuple[int, int] | None = None, refs: list | None = None
) -> str:
    """The one line saying whether tests ran after the last edit, or "" when there is none to say.

    Hooks never fail: the import, the read and the formatting all sit inside this guard, so any
    failure (a query past its deadline too) drops this line and leaves the rest of the context.
    With a window (cursor, top], only a change inside it speaks. `refs` is given the runs the
    line rests on.
    """
    try:
        from tabstop.core import proof

        found = proof.read(db, project, window)
        if window is not None and not found.changed:
            return ""
        if refs is not None:
            refs.extend(found.refs)
        return proof.card_line(found)
    except Exception:
        record_hook_failure("proof")  # quiet for the person, and a line for the maintainer
        return ""


def hook_json(event: str, context: str) -> str:
    """Format the one answer in the form Claude Code reads."""
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}
    )


HOOK_LOG_LIMIT = 100_000  # bytes, after which the log starts again


def _lock(handle) -> None:
    """Hold an exclusive lock on the log until it closes, where the system has one."""
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except (ImportError, OSError):
        pass  # Windows has no fcntl. O_APPEND alone keeps each line whole


def _debug(line: str) -> None:
    """Echo a failure line to stderr when TABSTOP_DEBUG is 1. Its own failure is dropped."""
    if os.environ.get("TABSTOP_DEBUG") == "1":
        with contextlib.suppress(Exception):
            emit.err(f"tabstop hook failed, {line}")


def record_hook_failure(hook_name: str) -> None:
    """Leave one line about a hook that failed, where a maintainer can find it, and stay quiet for
    the user. The line holds the time, the hook, the kind of error and where it was raised, and
    never the error's message, which can hold note text. It goes to `hook-errors.log` beside the
    store (mode 0600), and to stderr too when TABSTOP_DEBUG is 1, after the log. Nothing here may
    raise."""
    line = ""
    try:
        import traceback  # only a failed hook needs it
        from datetime import datetime, timezone

        from tabstop.store import paths

        kind, _, trace = sys.exc_info()
        tail = traceback.extract_tb(trace)[-1:]
        where = f"{Path(tail[0].filename).name}:{tail[0].lineno}" if tail else "unknown"
        line = (
            f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {hook_name} "
            f"{kind.__name__ if kind else 'Error'} at {where}"
        )
        log = paths.default_db_path().parent / "hook-errors.log"
        log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if log.is_symlink():  # never write through a link, with or without O_NOFOLLOW
            _debug(line)
            return
        descriptor = os.open(
            log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            _lock(handle)  # one writer at a time, so a restart cannot drop another's line
            if os.fstat(handle.fileno()).st_size > HOOK_LOG_LIMIT:
                os.ftruncate(
                    handle.fileno(), 0
                )  # the next write lands at the start, being O_APPEND
            handle.write(line + "\n")
        _debug(line)  # after the log, so a broken stderr cannot stop the log line
    except Exception:
        if line:
            _debug(line)  # the log failed, the echo may still reach a maintainer

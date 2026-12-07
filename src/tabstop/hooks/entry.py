"""The one door every hook and command enters by.

A hook runs on every prompt, so this module imports only what it needs to start a watchdog and
decide where to go. The hook code, the store and the renderer are imported after the watchdog is
running, and any failure, in an import or after, follows the hook rule: it never fails the session
and prints at most one fixed sentence with no stored text, path, count or exception text (stop
prints nothing).
"""

import contextlib
import importlib
import json
import os
import sys
import threading
import time

from tabstop.cli import emit

HOOKS = {
    # command: (event, seconds before the watchdog leaves, failure sentence, timeout sentence)
    "hook": (
        "SessionStart",
        11,
        "Tabstop could not load this project's notes. To see them, run tabstop status.",
        "Tabstop ran out of time loading this project's notes. To see them, run tabstop status.",
    ),
    "prompt": (
        "UserPromptSubmit",
        3.5,
        "Tabstop could not check for changes.",
        "Tabstop could not check for changes in time.",
    ),
    "stop": ("Stop", 3.5, "", ""),
}
HANDLER_MODULES = {"hook": "session", "prompt": "prompt", "stop": "catchup"}
leave = os._exit
JOIN_SECONDS = 1.0  # the most disarm waits for a cancelled watchdog thread to end
MARGIN = 0.3  # a backstop behind the hook's own watchdog, so the hook's answer wins


_claim = threading.Lock()
ACTIVE = False  # while a hook runs, its own watchdog shares this claim instead of resetting it


def note_failure(command: str) -> None:
    """Log a hook that failed before or outside its handler, as the handlers log their own."""
    try:
        from tabstop.hooks.guard import record_hook_failure

        record_hook_failure(command)
    except BaseException:  # nothing here may fail the hook or print
        pass


def claim() -> bool:
    """Take the right to print the one answer. Whoever claims first prints; the rest stay silent."""
    return _claim.acquire(blocking=False)


def reopen() -> None:
    """Make the claim available again, for a process that runs several hooks in turn."""
    with contextlib.suppress(RuntimeError):
        _claim.release()


def running(timer: threading.Timer) -> bool:
    """Whether the watchdog thread still exists. It asks the interpreter's thread list, never
    `is_alive`, because a join that a signal interrupted can leave `is_alive` false for a thread
    that is still running."""
    return timer in threading.enumerate()


def wait_ended(timer: threading.Timer, seconds: float) -> None:
    """Wait up to `seconds` for the thread to leave the interpreter's list. An interrupt during
    the wait does not end it, and the thread is polled when a join can no longer be trusted."""
    end = time.monotonic() + seconds
    while running(timer) and time.monotonic() < end:
        try:
            timer.join(max(0.0, end - time.monotonic()))
            if running(timer):
                time.sleep(0.005)  # a join that returned early must not spin
        except KeyboardInterrupt:
            continue


def disarm(timer: threading.Timer) -> None:
    """Stop a watchdog and wait for its thread to end, so no thread is alive when the interpreter
    shuts down. A cancelled Timer thread still wakes a moment later, and one that wakes during
    finalization is killed from inside with pthread_exit, which crashes CPython 3.11 and 3.12 on
    macOS (exit -11, nothing on stderr). The wait is short, as a cancelled timer returns at once,
    and bounded, so a thread stuck in a blocked write cannot hold the hook past its limit. The
    wait and the check after it ask the thread list, not `is_alive`, which an interrupted join can
    get wrong. When the thread is still there after the wait, the hook leaves through the same
    exit the watchdog uses, without a flush that could block with no watchdog left, so normal
    shutdown never runs with a live watchdog."""
    try:
        timer.cancel()
        if timer is not threading.current_thread():
            wait_ended(timer, JOIN_SECONDS)
    finally:  # also when the wait fails: never go on with a live watchdog
        if running(timer) and timer is not threading.current_thread():
            leave(0)  # no flush: every answer was flushed or written without blocking already


def write_now(text: str) -> None:
    """Write without ever blocking: a full pipe drops the sentence, which the hook rule allows."""
    emit.write_now(text)


def say(event: str, sentence: str) -> None:
    """Print the one fixed sentence, in the form Claude Code reads."""
    emit.line(answer(event, sentence), flush=True)


def answer(event: str, sentence: str) -> str:
    output = {"hookEventName": event, "additionalContext": sentence}
    return json.dumps({"hookSpecificOutput": output})


def run_hook(command: str) -> None:
    """Start the watchdog first, then import and run the hook.

    The watchdog covers the imports and stays armed through the hook; the hook's own, shorter,
    one fires first.
    """
    global ACTIVE  # noqa: PLW0603 - module state the hook's own watchdog reads
    event, seconds, failed, late = HOOKS[command]
    ACTIVE = True
    reopen()

    def fire() -> None:
        if late and claim():
            write_now(answer(event, late) + "\n")
        leave(0)  # whatever the pipe did: exit now

    dog = threading.Timer(seconds + MARGIN, fire)
    dog.daemon = True
    try:
        dog.start()  # inside the try, so an interrupt right after the thread starts is cleaned up
        try:
            stdin = sys.stdin.read()
            module = importlib.import_module("tabstop.hooks." + HANDLER_MODULES[command])
            getattr(module, command)(stdin)
        except (
            BaseException
        ):  # a failed import or anything the hook did not catch: never the exception
            note_failure(command)
            if failed and claim():
                write_now(answer(event, failed) + "\n")
        try:
            emit.flush()  # still under the watchdog; a full pipe is the watchdog's to end
        except (OSError, ValueError):
            leave(0)  # a closed reader: skip the interpreter's own flush of the broken stdout
    finally:
        disarm(dog)  # on every way out, so no watchdog thread is left for the shutdown
        ACTIVE = False  # a later hook in the same process (tests) starts with its own claim


def main() -> None:
    """Route hooks to the hook code and every other command to the command line."""
    arguments = sys.argv[1:]
    if len(arguments) == 1 and arguments[0] in HOOKS:
        if os.environ.get("TABSTOP_OFF") == "1":
            return
        run_hook(arguments[0])
        return
    from tabstop.cli.main import main as command_line  # argparse loads only here

    command_line()

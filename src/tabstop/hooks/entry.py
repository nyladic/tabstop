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
import signal
import sys
import threading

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
JOIN_SECONDS = 1.0  # the most one disarm waits to see a cancelled watchdog thread end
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


def disarm(timer: threading.Timer) -> None:
    """Stop a watchdog early and give its thread a moment to end, up to JOIN_SECONDS per call. The
    wait never decides whether the hook may leave: a hook process ends by `end`, not by normal
    interpreter shutdown, so a watchdog thread that is still running cannot be alive at shutdown.
    A signal that interrupts the wait is ignored for the same reason."""
    timer.cancel()
    if timer is not threading.current_thread():
        with contextlib.suppress(KeyboardInterrupt):  # the wait was only a courtesy
            timer.join(JOIN_SECONDS)


def protect(code: int = 0) -> None:
    """The first step of ending a hook: nothing after it can be stopped by a signal or held up
    for longer than JOIN_SECONDS. It ignores SIGINT and SIGTERM, blocks them in this thread and
    starts a daemon timer that exits with `code` if the steps after it block (a flush, a log
    lock). Calling it twice is harmless. Each step is guarded, and off the main thread or on
    Windows (no pthread_sigmask) the steps that cannot run are skipped."""
    with contextlib.suppress(BaseException):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if hasattr(signal, "pthread_sigmask"):
        with contextlib.suppress(BaseException):
            signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    with contextlib.suppress(BaseException):
        hard = threading.Timer(JOIN_SECONDS, leave, (code,))
        hard.daemon = True
        hard.start()


def end(code: int = 0) -> None:
    """End the hook process without interpreter shutdown, so no watchdog thread is waking while the
    interpreter finalizes (that crashes CPython 3.11 and 3.12 on macOS, exit -11). It calls
    `protect`, flushes stdout and stderr with each flush guarded, then exits with os._exit. The
    caller also calls `leave` in its own `finally`, so an exception here still exits. A hook that
    returns before `main` (TABSTOP_OFF=1, other commands) does not come here, and SIGKILL cannot
    be caught."""
    protect(code)
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(BaseException):  # a closed reader or a failing flush: still exit
            stream.flush()
    leave(code)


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
        try:
            run_hook(arguments[0])
        except BaseException:  # an interrupt too: logged, and the hook ends the same way
            protect(0)  # first, so a log that blocks cannot hold the exit
            note_failure(arguments[0])
        finally:
            try:
                end(0)  # the one exit of a hook process; tests call run_hook in-process
            finally:
                leave(0)  # when end itself failed
        return
    from tabstop.cli.main import main as command_line  # argparse loads only here

    command_line()

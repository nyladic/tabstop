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
leave = os._exit  # the watchdogs' exit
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


def mark_done() -> None:
    """Let go of the source claim, so a waiting source stays silent. Never fails."""
    try:
        from tabstop.hooks import claim as source_claim
    except BaseException:
        return
    source_claim.mark_done()


def finish(command: str, code: int = 0) -> None:
    """The one ordered end of a hook process: flush stdout, then stderr, each in its own try that
    logs the error to the hook error log, then `os._exit(code)`. `os._exit` skips interpreter
    shutdown, which is how Python documents leaving without teardown (os._exit, after flushing
    what must be written). It has no signal masking, no timer and no wait. `main` set SIGINT and
    SIGTERM to their default action, then unblocked them (a mask is inherited across exec), so
    even a signal already pending ends the process at once, with no interpreter shutdown.
    Claude Code's own hook timeout owns a hook that hangs, for example on a full pipe. A hook run
    with TABSTOP_OFF=1 returns without this."""
    emit.flush_each(lambda: note_failure(command))  # a failing flush is logged, we still exit
    mark_done()
    os._exit(code)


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
        mark_done()
        leave(0)  # whatever the pipe did: exit now

    dog = threading.Timer(seconds + MARGIN, fire)
    dog.daemon = True
    try:
        dog.start()  # inside the try, so an interrupt right after the thread starts is cleaned up
        try:
            stdin = sys.stdin.read()
            from tabstop.hooks import claim as source_claim

            if not source_claim.take(command, stdin):
                return  # another source runs this event, and it prints and records
            module = importlib.import_module("tabstop.hooks." + HANDLER_MODULES[command])
            getattr(module, command)(stdin)
        except (
            BaseException
        ):  # a failed import or anything the hook did not catch: never the exception
            note_failure(command)
            if failed and claim():
                write_now(answer(event, failed) + "\n")
    finally:
        dog.cancel()  # on every way out; a thread still sleeping dies with os._exit in finish()
        ACTIVE = False  # a later hook in the same process (tests) starts with its own claim


def main() -> None:
    """Route hooks to the hook code and every other command to the command line."""
    arguments = sys.argv[1:]
    if len(arguments) == 1 and arguments[0] in HOOKS:
        if os.environ.get("TABSTOP_OFF") == "1":
            return
        for number in (signal.SIGINT, signal.SIGTERM):  # the default action first, so a signal
            with contextlib.suppress(ValueError, OSError):  # pending under an inherited mask is
                signal.signal(number, signal.SIG_DFL)  # not handed to Python's own handler
        if hasattr(signal, "pthread_sigmask"):  # a mask is inherited across exec: then unblock
            with contextlib.suppress(ValueError, OSError):
                signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})
        try:
            run_hook(arguments[0])
        except BaseException:  # an interrupt too: logged, and the hook ends the same way
            note_failure(arguments[0])
        finish(arguments[0])  # the one exit of a hook process; tests call run_hook in-process
        return
    from tabstop.cli.main import main as command_line  # argparse loads only here

    command_line()

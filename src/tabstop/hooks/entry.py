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
    dog.start()
    try:
        stdin = sys.stdin.read()
        module = importlib.import_module("tabstop.hooks." + HANDLER_MODULES[command])
        getattr(module, command)(stdin)
    except BaseException:  # a failed import or anything the hook did not catch: never the exception
        note_failure(command)
        if failed and claim():
            write_now(answer(event, failed) + "\n")
    try:
        emit.flush()  # still under the watchdog; a full pipe is the watchdog's to end
    except (OSError, ValueError):
        dog.cancel()
        leave(0)  # a closed reader: skip the interpreter's own flush of the broken stdout
    dog.cancel()
    ACTIVE = False  # a later hook in the same process (tests) starts with its own claim


def stands_down() -> bool:
    """A hook that settings started stays silent while the plugin is on, since the plugin's own
    copy runs the same hook. Any trouble finding out means it runs."""
    if os.environ.get("TABSTOP_VIA") == "plugin":
        return False
    try:
        from tabstop.core import plugin

        return plugin.settings_copy_stands_down()
    except Exception:
        return False


def main() -> None:
    """Route hooks to the hook code and every other command to the command line."""
    arguments = sys.argv[1:]
    if len(arguments) == 1 and arguments[0] in HOOKS:
        if os.environ.get("TABSTOP_OFF") == "1":
            return
        if stands_down():
            return
        run_hook(arguments[0])
        return
    from tabstop.cli.main import main as command_line  # argparse loads only here

    command_line()

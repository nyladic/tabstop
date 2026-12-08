"""The one place Tabstop writes to stdout, stderr or the terminal.

Every command, hook, prompt, progress line and watch frame writes through here, and
tests/test_emit.py fails on a write anywhere else. Text is written as it is given, after
`finished`, the last check every line passes on its way out. A hook imports this module, so it
imports nothing heavy at load.
"""

import json
import os
import sys

# The streams are read at call time, never kept, so a test or `snapshot` that swaps them is obeyed.


def stdout():
    """The stream a command's answer goes to, for its width and colour checks."""
    return sys.stdout


def stderr():
    """The stream errors and progress go to, for its width and colour checks."""
    return sys.stderr


def finished(text: str) -> str:
    """The last pass every written line gets. Program escapes such as colour are kept, and the
    cleaner's lint marks are dropped outside lint mode."""
    from tabstop.core import textclean

    return textclean.emitted(text)


def out(text: str = "", end: str = "\n", flush: bool = False) -> None:
    """Write a command's answer."""
    sys.stdout.write(finished(text) + end)
    if flush:
        sys.stdout.flush()


def err(text: str = "", end: str = "\n", flush: bool = False) -> None:
    """Write an error, a warning or a progress line."""
    sys.stderr.write(finished(text) + end)
    if flush:
        sys.stderr.flush()


def line(*parts, sep: str = " ", end: str = "\n", file=None, flush: bool = False) -> None:
    """Write as print would, to stdout or to the stream given in `file`."""
    stream = file if file is not None else sys.stdout
    stream.write(finished(sep.join(str(part) for part in parts)) + end)
    if flush:
        stream.flush()


def frame(text: str, stream=None) -> None:
    """Write program-made terminal control, such as a progress line redrawn in place. Only
    Tabstop's own escapes come here, never stored text."""
    stream = stream or sys.stderr
    stream.write(text)
    stream.flush()


def at_home(value):
    """Every word of a document with the home folder written as ~, so no user name shows."""
    from tabstop.core import textclean

    if isinstance(value, str):
        return textclean.home(value)
    if isinstance(value, dict):
        return {key: at_home(member) for key, member in value.items()}
    if isinstance(value, list):
        return [at_home(member) for member in value]
    return value


def json_line(data: dict, ascii_only: bool = False) -> None:
    """Write one JSON document on its own line. Text that cannot be written as UTF-8 falls back
    to \\u escapes."""
    data = at_home(data)
    text = json.dumps(data, ensure_ascii=ascii_only)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = json.dumps(data)
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def replay(out_text: str, err_text: str, out_stream, err_stream) -> None:
    """Write output that was held while a command ran, once it is known to be whole."""
    out_stream.write(out_text)
    out_stream.flush()
    err_stream.write(err_text)
    err_stream.flush()


def delivered(text: str, stream=None) -> None:
    """Write text a delivery already built and cleaned, such as a reader program document."""
    from tabstop.core import textclean

    stream = stream or sys.stdout
    stream.write(textclean.home(text))
    stream.flush()


def ask(prompt: str = "", on_stderr: bool = False) -> str:
    """Ask a yes or no question and read the answer from the user."""
    if on_stderr:
        err(prompt, end="", flush=True)
        return input()
    return input(finished(prompt))


def write_now(text: str) -> None:
    """Write a hook's answer without ever blocking. A full pipe drops it, which the hook rule
    allows."""
    from tabstop.core import textclean

    text = textclean.home(text)
    try:
        if sys.stdout is sys.__stdout__ and sys.stdout is not None:
            os.set_blocking(1, False)
            os.write(1, text.encode("utf-8", "replace"))
        else:
            sys.stdout.write(text)
    except (OSError, ValueError):
        pass


def flush() -> None:
    sys.stdout.flush()


def flush_each(on_error) -> None:
    """Flush stdout, then stderr, each in its own try. A closed reader or a failing flush calls
    `on_error()` and the other stream is still flushed."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except BaseException:  # a closed reader or a failing flush: report it, go on
            on_error()


def silence() -> None:
    """Point stdout at the null device after its reader went away, so the exit writes nothing."""
    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())

"""Printing and failing in the one style every command shares."""

import os
import re
import shlex
import shutil
import sys
import time
from typing import Any, NoReturn

from tabstop.cli import emit
from tabstop.core import textclean
from tabstop.render import grid
from tabstop.render import prose as render_prose
from tabstop.render import text as render_text

SEMI = chr(59)  # joins the numbers of one colour escape
COLOURS = {
    "heading": "1",
    "name": "1",
    "main": "1",
    "match": "1;33",
    "dim": "2",
    "problem": "31",
    "error": "31",
    "ok": "32",
    "bad": "31",
    "code": "36",
    "needs": SEMI.join(("1", "31")),
}
BLUE = (91, 108, 255)  # the one colour Tabstop has, for section headings


def ambiguous(
    command: str, name: str, matches: list[str], code: int = 2, flag: str = ""
) -> NoReturn:
    """Refuse a name two folders share, with the exact command for the first of them. A command
    that takes the folder through a flag, such as todo --project, names that flag in the hint."""
    shown = [render_text.printable(one) for one in matches]
    way = f"{flag} and one of those paths" if flag else "one of those names"
    fail(
        f"{len(matches)} folders are named {render_text.printable(name)} ({', '.join(shown)})",
        f"Run it again with {way}, such as tabstop {command} "
        f"{flag + ' ' if flag else ''}{shlex.quote(matches[0])}.",
        code=code,
    )


def unknown_project(name: str, suggestion: str = "", code: int = 2, command: str = "") -> NoReturn:
    """Refuse a project nobody has notes for, naming the closest real one when there is one."""
    way = "To see your projects, run tabstop."
    if command == "import":  # a refused import says so, and why, and how to fix it
        fail(
            f"Tabstop has no project named {render_text.home_path(name)} here",
            "Nothing was imported. Run tabstop import again from a folder that matches "
            "that project, or pass the right project with --project. "
            + (f"{suggestion} " if suggestion else "")
            + way,
            code=code,
        )
    fail(
        f"Tabstop has no notes or messages for {render_text.home_path(name)} yet",
        f"{suggestion} {way}" if suggestion else way,
        code=code,
    )


def is_on(name: str) -> str:
    """The sentence for a project that is turned on and has had no session yet."""
    return (
        f"{render_text.printable(name)} is on, nothing recorded yet. "
        "Notes appear after your next AI session there."
    )


def show_json(data: dict) -> None:
    """Print one JSON object and nothing else.

    Text that cannot be written as UTF-8 falls back to \\u escapes.
    """
    from tabstop.render import jsonfields

    emit.json_line(jsonfields.clean_document(_JSON_RUN["document"], data))


# A holder rather than a module global: main sets it once, every later styler call reads it.
_JSON_RUN: dict[str, Any] = {"on": False, "contract": False, "document": ""}
STARTED = time.monotonic()  # when this process began, for a call that must end in 10 seconds
INTERNAL = "Tabstop hit an unexpected problem and gave no answer"
CONTRACT_EXITS = {"internal": 1, "bad_request": 2, "unknown_project": 2, "ambiguous_project": 2}
CONTRACT_EXITS |= {"unknown_id": 2, "ambiguous_id": 2, "not_ready": 3}


def set_json_document(name: str) -> None:
    """Name the plain --json document the run prints, so `show_json` cleans it by field type."""
    _JSON_RUN["document"] = name


def set_json_mode(on: bool) -> None:
    """Make the rest of the run plain on every stream, as --json promises."""
    _JSON_RUN["on"] = on


def contract_mode() -> bool:
    return _JSON_RUN["contract"]


def set_contract_mode(on: bool) -> None:
    """From here to the end of the run every failure is an error document, as contract 2 says."""
    _JSON_RUN["contract"] = on


def contract_error(code: str, message: str) -> NoReturn:
    """Print the contract's error document on stdout and end with its exit code."""
    from tabstop.core.contracttext import error_text as contract_text

    doc = {
        "contract": 2,
        "kind": "error",
        "error": {"code": code, "message": contract_text(message)},
    }
    emit.json_line(doc, ascii_only=True)
    sys.exit(CONTRACT_EXITS[code])


def colour_allowed(stream) -> bool:
    """Allow escapes only on a real terminal with no NO_COLOR, no dumb TERM and no --json."""
    return not (
        _JSON_RUN["on"]
        or not stream.isatty()
        or os.environ.get("NO_COLOR")
        or os.environ.get("TERM") == "dumb"
    )


def section_code() -> str:
    """The escape for a section heading, bold with the blue the terminal can show.

    24-bit colour when COLORTERM says so, else the nearest of 256 colours, else bold alone, since
    the blue of a 16-colour terminal is unreadable on many dark themes.
    """
    if os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return SEMI.join(("1", "38", "2", *map(str, BLUE)))
    if "256color" in os.environ.get("TERM", ""):
        return SEMI.join(("1", "38", "5", "63"))
    return "1"


def styler(stream):
    """Colour only where colour_allowed, deciding for each stream on its own."""
    if not colour_allowed(stream):
        return render_text.plain
    return lambda kind, text: (
        f"\033[{section_code() if kind == 'section' else COLOURS[kind]}m{text}\033[0m"
    )


def match_style(stream):
    """How a searched word is marked: bold yellow on a colour terminal, bold alone when colour is
    switched off, and not at all when the output is not a terminal.
    """
    if _JSON_RUN["on"] or not stream.isatty():
        return str
    code = "1" if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb" else "1;33"
    return lambda text: f"\033[{code}m{text}\033[0m"


def raised_text() -> str:
    """Return the message of the exception being handled.

    Only for exceptions whose text this product wrote itself (an unknown ID, a store of another
    version, a mistyped date range). OS, database and subprocess errors name paths and stored words,
    so they get a fixed sentence at the handler.
    """
    return str(sys.exc_info()[1])


def fail_message(text: str, code: int = 2) -> NoReturn:
    """End with a message that is already whole, such as one that ends in a path."""
    if _JSON_RUN["contract"]:
        contract_error({2: "bad_request", 3: "not_ready"}.get(code, "internal"), text)
    clean = render_text.printable_lines(text)
    emit.line(error_text(clean, screen_width(emit.stderr())), file=emit.stderr())
    sys.exit(code)


def fail_as_raised(code: int = 2) -> NoReturn:
    """End with the handled product exception's message and its next step."""
    fail(raised_text(), getattr(sys.exc_info()[1], "next_step", ""), code=code)


def fail(
    problem: str,
    next_step: str = "",
    arguments: tuple[str, ...] | list[str] = (),
    code: int = 2,
) -> NoReturn:
    """End with one error style: what went wrong, then what to do next.

    Arguments are the user's own, so they are never rewritten.
    """
    if _JSON_RUN["contract"]:
        codes = {2: "bad_request", 3: "not_ready"}
        contract_error(codes.get(code, "internal"), f"{problem} {next_step}".strip())
    text = render_text.printable(problem).rstrip(". ") + "."
    if next_step:
        gap = "" if next_step.startswith("\n") else " "
        text += gap + render_text.printable_lines(next_step)
    if arguments:
        text += " " + render_text.printable(shlex.join(arguments))
    emit.line(error_text(text, screen_width(emit.stderr())), file=emit.stderr())
    sys.exit(code)


def verbatim(paragraph: str) -> bool:
    """A line after the first that is a path or a command: never wrapped, a cut one is no use."""
    return paragraph.startswith((" ", "/", "~")) or paragraph[1:3] == ":\\"


def error_text(text: str, width: int) -> str:
    """One error in plain sentences, with no prefix, wrapped to the width.

    A new line in the text starts a line of its own. A path or an indented command on one is kept
    whole, and so is a command inside a sentence.
    """
    first, *rest = text.split("\n")
    lines = held_wrap(first, width)
    for paragraph in rest:
        lines += [paragraph] if verbatim(paragraph) else held_wrap(paragraph, width)
    return "\n".join(lines)


def held_wrap(text: str, width: int) -> list[str]:
    """Wrap one paragraph, never inside a command it offers, so the command copies whole."""
    held = render_prose.hold_commands(text)
    lines = render_text.wrap_cells(held, width, render_prose.GLUE)
    return [line.replace(render_prose.GLUE, " ") for line in lines]


def say(text: str = "") -> None:
    """Print, wrapping on a terminal any line wider than it. Piped output is not changed."""
    emit.line(render_text.fitted(text, terminal_width()))


def say_laid_out(text: str) -> None:
    """Print a screen that wrapped its own lines to the terminal, untouched. A line left long on
    purpose, such as a restore command, then wraps only on screen and still copies whole."""
    emit.line(text)


def prose_width() -> int:
    """The width format D wraps to: the terminal's, or 80 when it cannot tell (a pipe, or none)."""
    columns = shutil.get_terminal_size((80, 24)).columns or 80
    return max(columns, 30)


def screen_width(stream=None) -> int:
    """The width a screen is laid out at, 96 columns when the stream is not a terminal."""
    stream = stream or emit.stdout()
    columns = (shutil.get_terminal_size().columns or 80) if stream.isatty() else None
    return grid.screen_width(columns)


def show(lines: list[str]) -> None:
    """Print a screen's lines, as they were laid out."""
    emit.line("\n".join(lines))


def terminal_width() -> int | None:
    """Wrap records only for a real terminal; piped output keeps one record per line."""
    return (
        (shutil.get_terminal_size().columns or 80) if emit.stdout().isatty() else None
    )  # a terminal that reports 0 columns: Python 3.10 gives no fallback


class ReadProgress:
    """One line on a real terminal while a long read goes on, rewritten in place and cleared when
    it ends. Nothing shows in a pipe, in --json, or for a read too short to wait for. Hooks never
    read this way."""

    SHOWN_FROM = 64 * 1024 * 1024

    def __init__(self, stream=None):
        self.stream = stream or emit.stderr()
        self.width = 0

    def __call__(self, done: int, total: int) -> None:
        if total < self.SHOWN_FROM or _JSON_RUN["on"] or not self.stream.isatty():
            return
        room = (shutil.get_terminal_size().columns or 80) - 1  # the last column would wrap
        amount = read_amount(done, total)
        line = f"Reading past sessions ({amount})"
        line = (line if len(line) <= room else amount)[:room]
        emit.frame("\r" + line.ljust(min(self.width, room)), self.stream)
        self.width = max(self.width, len(line))

    def close(self) -> None:
        if self.width:
            room = (shutil.get_terminal_size().columns or 80) - 1
            emit.frame("\r" + " " * min(self.width, room) + "\r", self.stream)
            self.width = 0


def read_amount(done: int, total: int) -> str:
    """`1.2 of 3.3 GB`, or `310 of 900 MB` below a gigabyte."""
    if total >= 1024**3:
        return f"{done / 1024**3:.1f} of {total / 1024**3:.1f} GB"
    return f"{done // 1024**2} of {total // 1024**2} MB"


def command_path(root: str) -> str:
    """A folder as a command shows it: the home folder as ~, which the shell expands, and the
    rest quoted when it needs that, so the command runs and never prints the home path. A folder
    that masking would change, such as another account's home, shows as a placeholder."""
    shown = render_text.tilde(root)
    home = shown == "~" or shown.startswith("~/")
    rest = shown[2:] if shown.startswith("~/") else ("" if home else shown)
    safe = re.fullmatch(r"[\w@%+=:,./-]+", rest) if rest else True
    lead = ("~/" if rest else "~") if home else ""
    shown = lead + (rest if safe else shlex.quote(rest))
    masked = textclean.home(render_text.printable(shown))
    # Masking another account's folder writes it as ~, which a shell expands to this account's
    # home, so a command that names it would act on the wrong folder. A placeholder is honest.
    return shown if masked == shown else "<folder>"

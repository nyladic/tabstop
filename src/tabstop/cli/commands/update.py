"""`tabstop update` runs the package manager that installed Tabstop, then says what changed.

Tabstop makes no network call and imports no network library. The package manager it runs is
the one that downloads, and it runs as an exact argument list with no shell. When the install
method cannot be told, nothing runs.
"""

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from tabstop import __version__
from tabstop.cli import emit
from tabstop.cli.output import fail, prose_width
from tabstop.core import changelog
from tabstop.render import phrase, text

COMMANDS = {
    "uv": ["uv", "tool", "upgrade", "tabstop"],
    "pipx": ["pipx", "upgrade", "tabstop"],
}
# The folders each manager keeps its tools in, as the last parts of a path to this copy's Python.
MARKERS = {"uv": ("uv", "tools", "tabstop"), "pipx": ("pipx", "venvs", "tabstop")}
# What each manager is asked for its tools folder, when the default folder was changed.
FOLDER_ASKS = {
    "uv": ["uv", "tool", "dir"],
    "pipx": ["pipx", "environment", "--value", "PIPX_LOCAL_VENVS"],
}
CHANGES_FLAG = "--changes-since"
ASK_SECONDS = 20
UPGRADE_SECONDS = 600


@dataclass(frozen=True)
class Method:
    tool: str
    why: str


def in_folder(path: Path, parts: tuple[str, ...]) -> bool:
    """Whether `path` has the folder names `parts` one after another."""
    names = [part.lower() for part in path.parts]
    wanted = [part.lower() for part in parts]
    return any(names[n : n + len(wanted)] == wanted for n in range(len(names)))


def ask(argv: list[str]) -> str | None:
    """The first line a manager answers, or None when it is missing or fails."""
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=ASK_SECONDS, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = done.stdout.strip().splitlines()
    return lines[0].strip() if done.returncode == 0 and lines else None


def detect(prefix: str | None = None) -> Method | None:
    """How this copy was installed, or None when it cannot be told.

    First the path of the running Python is read, because a uv or pipx tool lives in its own
    folder named for it. When that shows neither, each manager is asked where its tools are kept,
    which covers a folder moved with UV_TOOL_DIR or PIPX_HOME. A copy found by both or by
    neither is not guessed at.
    """
    where = Path(prefix or sys.prefix).resolve()
    by_path = [tool for tool, parts in MARKERS.items() if in_folder(where, parts)]
    if len(by_path) == 1:
        tool = by_path[0]
        folder = ask(FOLDER_ASKS[tool])
        if folder is None and shutil.which(tool):
            return None  # the manager is there but would not say where it keeps its tools
        if folder and not where.is_relative_to(Path(folder).resolve() / "tabstop"):
            return (
                None  # the manager now keeps its tools elsewhere, so it would upgrade another copy
            )
        return Method(tool, f"this copy runs from the folder {tool} keeps its tabstop tool in")
    if by_path:
        return None
    by_ask = []
    for tool, argv in FOLDER_ASKS.items():
        folder = ask(argv)
        if folder and where.is_relative_to(Path(folder).resolve() / "tabstop"):
            by_ask.append(tool)
    if len(by_ask) == 1:
        return Method(by_ask[0], f"{by_ask[0]} says this copy is in its tools folder")
    return None


def reader_argv(old: str) -> list[str]:
    """The command that starts the upgraded copy to say what changed since `old`. The -I keeps a
    tabstop.py in the current folder from shadowing the package."""
    return [sys.executable, "-I", "-m", "tabstop", "update", CHANGES_FLAG, old]


def both_commands() -> str:
    return (
        "Nothing was changed. If uv installed it, run this.\n"
        "  uv tool upgrade tabstop\n"
        "If pipx did, run this.\n"
        "  pipx upgrade tabstop"
    )


def upgrade(method: Method) -> None:
    """Run the manager's upgrade and show what it said. A failure ends the command."""
    argv = COMMANDS[method.tool]
    try:
        done = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=UPGRADE_SECONDS,
        )
    except subprocess.TimeoutExpired:
        fail(
            f"{method.tool} did not finish upgrading Tabstop in {UPGRADE_SECONDS} seconds",
            "The install may have changed. Run tabstop --version to see which version is "
            f"installed, then run this yourself.\n  {' '.join(argv)}",
            code=1,
        )
    except (OSError, subprocess.SubprocessError):
        fail(
            f"Tabstop could not run {method.tool}",
            f"Check that {method.tool} is on your PATH. Nothing was changed.",
            code=1,
        )
    said = text.printable_lines(done.stdout.strip())
    if done.returncode != 0:
        if said:
            emit.line(said, file=emit.stderr())
        fail(
            f"{method.tool} could not upgrade Tabstop and exited with {done.returncode}",
            "The install may have changed. Run tabstop --version to see which version is "
            f"installed. To see why it failed, run this yourself.\n  {' '.join(argv)}",
            code=1,
        )
    if said:
        emit.line(said)


def changes(old: str, new: str = __version__, source: str | None = None) -> None:
    """Say what version this copy is, and print the changelog sections after `old`."""
    if changelog.parse(old) is None:
        fail("The version to compare with is not a number such as 0.4.0", "", code=2)
    if changelog.key(old) >= changelog.key(new):
        emit.line(f"Tabstop is at {new}, so there was nothing newer to install.")
        return
    emit.line(f"Tabstop was updated from {old} to {new}.")
    found = changelog.between(changelog.bundled() if source is None else source, old, new)
    if not found:
        emit.line("This copy holds no changelog, so see CHANGELOG.md in the Tabstop repository.")
        return
    for version, date, body in found:
        emit.line()
        emit.line(phrase.with_aside(version, date))
        emit.line(changelog.plain(body, prose_width()))


def update(show_since: str | None = None) -> None:
    """Upgrade with the manager that installed this copy, then hand over to the new copy."""
    if show_since:
        changes(show_since)
        return
    method = detect()
    if method is None:
        fail("Tabstop cannot tell whether uv or pipx installed this copy", both_commands())
    emit.line(f"Updating Tabstop with {method.tool}, because {method.why}.")
    upgrade(method)
    # The new copy knows its own version and ships its own changelog, so it says what changed.
    # -I keeps a tabstop.py in the current folder from shadowing the package.
    try:
        ran = subprocess.run(
            reader_argv(__version__),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=ASK_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        fail(
            "Tabstop was upgraded but could not read its new version",
            "To check it, run tabstop --version.",
            code=1,
        )
    emit.line(text.printable_lines(ran.stdout.rstrip("\n")))
    if ran.returncode != 0:
        sys.exit(1)

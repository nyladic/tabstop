"""One print and one record per hook event, however many sources hold the hook.

A plugin and a settings file can both run the same hook, and neither Claude Code nor Codex runs one
command once across them (Claude Code: "A plugin's or skill's copy of the same handler stays
separate"; Codex: "can run it twice"). So the first source to take a claim for one event runs the
hook and every other stays silent and records nothing. The key is only what the tool sends:
the session, the event, and for a prompt or a stop the turn (`prompt_id` in Claude Code, `turn_id`
in Codex). A start has no turn, so its key is the session and the start `source`, and it holds for
`WINDOW` seconds, so a second resume later is its own start. A call with no exact key is never
claimed and always runs: a lost card costs more than a repeated one.

The claim is a file under `<store>.claims/` held with `flock`, which the kernel drops when its owner
dies. The owner marks it done when it ends. A source that finds it held waits up to `WAIT` seconds,
stays silent when it turns done, and takes it over when the owner died before it finished, and the
lock lets only one waiter do that. An older Tabstop knows no claim and prints on its own, so a copy
that finds a settings hook run by a program that never registered here yields to it, silently.
"""

import contextlib
import hashlib
import json
import os
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # no flock here: no claim is ever taken, and every call runs
    fcntl = None  # type: ignore[assignment]

WAIT = 3.0  # seconds a second source waits for a live owner
WINDOW = 10.0  # seconds a start claim holds
KEEP = 86400  # seconds a claim file stays before the next claim sweeps it
POLL = 0.02
clock = time.time
sleep = time.sleep
_held: list = []  # the open claim file of this process, locked until it is marked done


def folder() -> Path:
    from tabstop.store import paths

    return Path(str(paths.default_db_path()) + ".claims")


def stat_of(data: dict) -> str:
    path = data.get("transcript_path")
    try:
        found = os.stat(path) if isinstance(path, str) and path else None
    except OSError:
        found = None
    return f"{found.st_size}:{found.st_mtime_ns}" if found else ""


def key(command: str, data: object) -> str | None:
    """The exact key of one hook call, or None when the input does not give one."""
    if not isinstance(data, dict):
        return None
    session = data.get("session_id")
    if not isinstance(session, str) or not session:
        return None
    if command == "hook":
        source = data.get("source")
        if not isinstance(source, str) or not source:
            return None
        return json.dumps([command, session, source, stat_of(data)])
    for name in ("prompt_id", "turn_id"):
        turn = data.get(name)
        if isinstance(turn, str) and turn:
            more = [stat_of(data)] if command == "stop" else []  # a later stop is a longer turn
            return json.dumps([command, session, turn, *more])
    return None


def program_id(executable: str, script: str) -> str:
    both = f"{os.path.realpath(executable)}\0{os.path.realpath(script)}"
    return hashlib.sha256(both.encode()).hexdigest()[:32]


def register(executable: str, script: str) -> None:
    """Say that this program takes part in claims, so no other copy yields to it."""
    marks = folder() / "exe"
    marks.mkdir(parents=True, exist_ok=True)
    (marks / program_id(executable, script)).touch()


def older_program_prints(data: dict) -> bool:
    """Whether a settings hook runs a program that exists and never registered: an older copy."""
    import shlex
    import sys

    from tabstop.cli import settings
    from tabstop.hooks import codex_input
    from tabstop.hooks.guard import SELF

    mine = f"{shlex.quote(sys.executable)} {shlex.quote(str(SELF))}"
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    if "turn_id" in data or codex_input.is_codex(data):  # Codex looks only at its own hooks file
        codex = os.environ.get("TABSTOP_CODEX_HOME") or os.environ.get("CODEX_HOME")
        places = [Path(codex or Path.home() / ".codex") / "hooks.json"]
    else:
        places = [settings.settings_path(None), *settings.session_settings_files(cwd)]
    for path in places:
        for line in settings.our_hook_lines(path):
            if settings.runs_by(line, mine):
                continue
            try:
                program = shlex.split(line)[:2]
            except ValueError:
                continue
            if (
                len(program) == 2
                and os.path.isfile(program[1])
                and not (folder() / "exe" / program_id(*program)).exists()
            ):
                return True
    return False


def take(command: str, stdin: str) -> bool:
    """True when this call runs the hook, False when another source or an older copy has it."""
    if fcntl is None:
        return True
    try:
        data = json.loads(stdin)
        import sys

        from tabstop.hooks.guard import SELF

        register(sys.executable, str(SELF))
        name = key(command, data)
        if name is None:
            return True
        if older_program_prints(data):
            return False
        return claim(name, command == "hook")
    except Exception:  # an unreadable input or folder never costs the card
        return True


def sweep(root: Path) -> None:
    cutoff = time.time() - KEEP
    for entry in os.scandir(root):
        with contextlib.suppress(OSError):
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                os.unlink(entry.path)


def claim(name: str, start: bool) -> bool:
    root = folder()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        sweep(root)
    path = root / hashlib.sha256(name.encode()).hexdigest()[:32]
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    stop = time.monotonic() + WAIT
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= stop:
                    os.close(fd)
                    return False  # a live owner still has it, and it will print
                sleep(POLL)
                continue
            seen = os.pread(fd, 100, 0).decode("ascii", "replace").split()
            if seen[:1] == ["done"] and not (start and expired(seen)):
                os.close(fd)
                return False
            os.ftruncate(fd, 0)
            os.pwrite(fd, f"claimed {clock()}\n".encode(), 0)
            _held.append(fd)
            return True
    except BaseException:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise


def expired(seen: list) -> bool:
    try:
        return clock() - float(seen[1]) >= WINDOW
    except (IndexError, ValueError):
        return True


def mark_done() -> None:
    """Say the hook ended, and let go of the claim. Safe to call with no claim held."""
    while _held:
        fd = _held.pop()
        with contextlib.suppress(OSError):
            os.ftruncate(fd, 0)
            os.pwrite(fd, f"done {clock()}\n".encode(), 0)
        with contextlib.suppress(OSError):
            os.close(fd)

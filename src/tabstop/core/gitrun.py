"""The one way Tabstop runs git, so every call is read-only in effect and bound to one folder."""

import contextlib
import os
import re
import signal
import subprocess
import threading
import time
from contextvars import ContextVar
from pathlib import Path

# Settings put before the subcommand. A repository's own config can name a program for git to run,
# in a hook, a file monitor, a signature check, a diff driver, a pager or a credential helper, so
# every one is switched off or pointed at nothing. A program path set to /dev/null cannot run.
# Nothing here pages or prompts.
SETTINGS = (
    "core.fsmonitor=false",
    "core.hooksPath=/dev/null",
    "core.pager=cat",
    "core.askPass=/dev/null",
    "core.sshCommand=/dev/null",
    "log.showSignature=false",
    "diff.external=",
    "gpg.program=/dev/null",
    "gpg.openpgp.program=/dev/null",
    "gpg.x509.program=/dev/null",
    "gpg.ssh.program=/dev/null",
    "credential.helper=",
    "diff.ignoreSubmodules=all",
    "gc.auto=0",
    "maintenance.auto=false",
)
OPTIONS = ("--no-pager", *(item for setting in SETTINGS for item in ("-c", setting)))
# Added after the subcommand, where git accepts them, so a log or diff shows no signature check,
# external diff program or text conversion filter.
SUBCOMMAND_FLAGS = {
    "log": ("--no-show-signature", "--no-ext-diff", "--no-textconv"),
    "show": ("--no-show-signature", "--no-ext-diff", "--no-textconv"),
    "diff": ("--no-ext-diff", "--no-textconv", "--ignore-submodules=all"),
    # A submodule has its own config, which is never checked, so its files are never compared.
    "status": ("--ignore-submodules=all",),
}


class NotRepository(FileNotFoundError):
    """The folder is in no git repository."""


class Refused(FileNotFoundError):
    """The folder is in the home folder's own repository, or one that holds the home folder."""


class UnsafeConfig(OSError):
    """The repository's own config names a filter program, or could not be read, so status and
    diff are not run."""


def home_folder() -> Path:
    """The home folder git discovery must never rise above."""
    return Path(os.path.expanduser("~")).resolve()


def clean_environment(extra: dict | None = None) -> dict:
    """The environment git runs in. Every GIT_* variable is removed, since any of them can change
    which repository git reads or what it shows. Git is told not to look above the home folder, and
    not to take optional locks, so a read never writes to the repository."""
    given = os.environ.get("GIT_CEILING_DIRECTORIES", "")
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    parent = os.path.expanduser("~").rstrip(os.sep) or os.sep
    ceilings = {str(Path(parent).parent), str(home_folder().parent)}
    if os.environ.get("TABSTOP_TEST_GUARD"):  # a test run keeps the ceilings its helper set
        ceilings |= {one for one in given.split(os.pathsep) if one}
    env["GIT_CEILING_DIRECTORIES"] = os.pathsep.join(sorted(ceilings))
    env["GIT_OPTIONAL_LOCKS"] = "0"  # a status here never takes the index lock from the user's git
    env.update(extra or {})
    return env


def decoded(done: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    """The result with its output as text. Git writes paths as UTF-8, whatever the locale, so the
    bytes are decoded as UTF-8 and a byte that is not UTF-8 is kept as a surrogate escape, which
    makes the same path compare equal wherever it is read."""
    for name in ("stdout", "stderr"):
        value = getattr(done, name)
        if isinstance(value, bytes):
            setattr(done, name, value.decode("utf-8", "surrogateescape"))
    return done


class Budget:
    """One deadline that several git processes share. It starts when the first one asks."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.end: float | None = None

    def left(self) -> float:
        if self.end is None:
            self.end = time.monotonic() + self.seconds
        return self.end - time.monotonic()


_BUDGET: ContextVar[Budget | None] = ContextVar("git_budget", default=None)
REAP_SECONDS = 0.2  # for a killed git to leave
CAPTURE_BYTES = 1 << 20  # of one stream under a budget, and past it there is no answer


class Oversized(OSError):
    """Git wrote more than is read, so its answer is not known."""


def _drain(pipe, held: bytearray) -> None:
    """Read a pipe to its end, keeping no more than one byte past the cap."""
    with contextlib.suppress(OSError, ValueError), pipe:
        while chunk := pipe.read1(65536):
            held += chunk[: CAPTURE_BYTES + 1 - len(held)]


def _feed(pipe, data: bytes) -> None:
    """Give a process its input and close the pipe. One that stops reading early is no error."""
    with contextlib.suppress(OSError, ValueError), pipe:
        pipe.write(data)


@contextlib.contextmanager
def bounded(budget: Budget | None):
    """Hold every git process started inside to what is left of `budget`. None changes nothing."""
    held = _BUDGET.set(budget or _BUDGET.get())
    try:
        yield
    finally:
        _BUDGET.reset(held)


def _execute(
    args: list[str], *, timeout: float, env: dict, check: bool = False, data: bytes | None = None
) -> subprocess.CompletedProcess:
    """Run one git command line. Under a budget it gets only the time left, none when that is
    spent, and runs in its own session, so a timeout kills everything it started."""
    stdin = subprocess.DEVNULL if data is None else None
    budget = _BUDGET.get()
    if budget is None:
        return subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            check=check,
            env=env,
            stdin=stdin,
            input=data,
        )
    room = min(timeout, budget.left())
    if room <= 0:
        raise subprocess.TimeoutExpired(args, 0)
    process = subprocess.Popen(
        args,
        stdin=subprocess.PIPE if data is not None else stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=True,
    )
    if data is not None:  # written while the output is read, so neither side waits on the other
        feeder = threading.Thread(target=_feed, args=(process.stdin, data), daemon=True)
        process.stdin = None
        feeder.start()
    held = []
    for name in ("stdout", "stderr"):  # read here, so that communicate only waits
        kept = bytearray()
        reader = threading.Thread(target=_drain, args=(getattr(process, name), kept), daemon=True)
        setattr(process, name, None)
        reader.start()
        held.append((reader, kept))
    try:
        for reader, _ in held:
            reader.join(max(budget.left(), 0))
        process.communicate(timeout=max(min(timeout, budget.left()), 0))
        if any(reader.is_alive() for reader, _ in held):  # a child of git still holds a pipe
            raise subprocess.TimeoutExpired(args, room)
    except BaseException:
        _kill(process)
        raise
    if any(len(kept) > CAPTURE_BYTES for _, kept in held):
        raise Oversized("git wrote more than is read")
    out, err = (bytes(kept) for _, kept in held)
    if check and process.returncode:
        raise subprocess.CalledProcessError(process.returncode, args, out, err)
    return subprocess.CompletedProcess(args, process.returncode, out, err)


def _kill(process: subprocess.Popen) -> None:
    """Kill the process group and wait a bounded time. No pipe is read to its end here, since a
    child that left the group can hold one open for ever."""
    try:
        if hasattr(os, "killpg"):  # Windows has no process groups
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except OSError:
        process.kill()
    for pipe in (process.stdin, process.stdout, process.stderr):
        if pipe is not None:
            with contextlib.suppress(OSError):
                pipe.close()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=REAP_SECONDS)


def _plain(root: str, *args: str, timeout: float) -> subprocess.CompletedProcess:
    return decoded(_execute(command(root, *args), timeout=timeout, env=clean_environment()))


_TOPS: dict[tuple[str, str], Path | Refused | NotRepository] = {}


def toplevel(root: str, timeout: float = 2) -> Path:
    """The top folder of the repository that holds `root`, as git itself discovers it. That covers
    a submodule, a repository with a separate git directory, a linked worktree and a folder inside
    a repository. NotRepository when there is none, and Refused when that top folder is the home
    folder or holds it, as a dotfiles repository does. Each of these three answers is kept for the
    life of the process, per resolved folder, whatever the timeout of the call that found it. A
    timeout or a failure to run git is not kept."""
    if not os.path.isdir(root):
        raise FileNotFoundError(f"{root} is not a folder")
    key = (str(Path(root).resolve()), str(home_folder()))
    if key not in _TOPS:
        if len(_TOPS) >= 512:
            _TOPS.clear()
        try:
            _TOPS[key] = _toplevel(key[0], timeout)
        except (Refused, NotRepository) as answer:
            _TOPS[key] = answer
    kept = _TOPS[key]
    if isinstance(kept, Exception):
        raise type(kept)(*kept.args)  # a fresh error, so no traceback piles up
    return kept


def forget() -> None:
    """Drop what is kept per folder. Only tests need this, nothing in the program does."""
    _TOPS.clear()
    _CLEAR.clear()


def _toplevel(root: str, timeout: float) -> Path:
    done = _plain(root, "rev-parse", "--show-toplevel", timeout=timeout)
    top = done.stdout.strip()
    if done.returncode or not top:
        raise NotRepository(f"{root} is in no git repository")
    found = Path(top).resolve()
    home = home_folder()
    if found == home or found in home.parents:
        raise Refused(f"{root} is in a repository that holds the home folder")
    return found


def owns_repository(root: str, timeout: float = 1) -> bool:
    """The one repository rule, see `toplevel`. True when git finds a repository for the folder
    that is not the home folder's own, or one above it, within `timeout` seconds."""
    try:
        toplevel(root, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


FILTER_KEY = re.compile(r"filter\..+\.(?:clean|smudge|process)", re.IGNORECASE)
# Subcommands that may run a clean filter to compare a changed file with its committed text.
FILTERING = {"status", "diff"}
# Where a filter is allowed. Only the owner's own config, since a repository's config, its
# worktree config and anything they include is controlled by whoever made the repository.
TRUSTED_SCOPES = {"global", "system"}


_CLEAR: set[str] = set()


def check_filters(root: str, timeout: float = 2) -> None:
    """Refuse (UnsafeConfig) when git's effective config, includes and worktree config as well,
    names a clean, smudge or process filter anywhere but the global and system config, such as
    git-lfs, or when the config cannot be read. A folder that passed is not checked again in this
    process, whatever the timeout."""
    key = str(Path(root).resolve())
    if key in _CLEAR:
        return
    for scope, name in _filter_keys(key, timeout):
        if FILTER_KEY.fullmatch(name) and scope not in TRUSTED_SCOPES:
            raise UnsafeConfig("the repository's config names a filter program")
    if len(_CLEAR) >= 512:
        _CLEAR.clear()
    _CLEAR.add(key)


def _config(root: str, timeout: float, *args: str) -> subprocess.CompletedProcess:
    try:
        return _plain(root, "config", *args, "-z", "--get-regexp", r"^filter\.", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        raise UnsafeConfig("the git config could not be read") from error


def _filter_keys(root: str, timeout: float) -> list[tuple[str, str]]:
    """Every (scope, key) of the filter settings. Git 2.26 and later list them all with their
    scope in one call. Older git (the call exits 129, or says it does not know the option) gets
    the two scopes a repository controls, its local and its worktree config, one call each, which
    git 2.20 and later accept. UnsafeConfig when the config cannot be read."""
    done = _config(root, timeout, "--show-scope", "--includes", "--name-only")
    if done.returncode == 1 and not done.stdout:
        return []
    if not done.returncode:
        parts = done.stdout.split("\0")
        if parts and not parts[-1]:
            parts.pop()
        if len(parts) % 2:
            raise UnsafeConfig("the git config could not be read")
        return list(zip(parts[0::2], parts[1::2]))
    if done.returncode != 129 and "unknown option" not in done.stderr:
        raise UnsafeConfig("the git config could not be read")
    found = []
    for scope in ("local", "worktree"):
        old = _config(root, timeout, f"--{scope}", "--includes")
        if old.returncode == 1 and not old.stdout:
            continue
        if old.returncode:
            raise UnsafeConfig("the git config could not be read")
        # with -z each entry is "key", a newline, then the value, ended by a zero byte
        found += [(scope, entry.split("\n", 1)[0]) for entry in old.stdout.split("\0") if entry]
    return found


def command(root: str, *args: str) -> list[str]:
    """The whole command line. The subcommand is the first word that is not an option or the value
    of a `-c` before it."""
    args_list, at = list(args), 0
    while at < len(args_list) and args_list[at].startswith("-"):
        if args_list[at] != "-c":
            raise ValueError(f"git option {args_list[at]} is not allowed before the subcommand")
        at += 2
    if at < len(args_list):
        args_list[at + 1 : at + 1] = SUBCOMMAND_FLAGS.get(args_list[at], ())
    return ["git", *OPTIONS, "-C", root, *args_list]


def run(
    root: str,
    *args: str,
    timeout: float = 2,
    check: bool = True,
    text: bool = True,
    extra_env: dict | None = None,
    stdin: str | None = None,
) -> subprocess.CompletedProcess:
    """Run one git command in `root`. The folder must be in a repository that is not the home
    folder's own (see `toplevel`), else NotRepository or Refused, both FileNotFoundError. Before
    status or diff, a repository filter program refuses the call with UnsafeConfig."""
    toplevel(root, timeout=timeout)
    if args and args[0] in FILTERING:
        check_filters(root, timeout=timeout)
    done = _execute(
        command(root, *args),
        timeout=timeout,
        check=check,
        env=clean_environment(extra_env),
        data=stdin.encode("utf-8", "surrogateescape") if stdin is not None else None,
    )
    return decoded(done) if text else done

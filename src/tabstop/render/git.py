"""What git says about a project's checkout, always read live and never stored."""

import re
from datetime import datetime, timezone
from pathlib import Path

from tabstop.core import isotime

from .text import counted, printable

LOG_FORMAT = "--format=%h%x1f%ct%x1f%s"
SHA = re.compile("[0-9a-f]{7,64}")


def git_output(folder: str, *args: str) -> str | None:
    """Run one git command, or return None when it cannot answer."""
    import subprocess  # not on the hook path

    from tabstop.core import gitrun

    try:
        return gitrun.run(folder, *args).stdout
    except (OSError, subprocess.SubprocessError):
        return None


LAST_COMMIT_TIMEOUT = 1.0  # seconds for one lookup
LAST_COMMIT_BUDGET = 1.5  # seconds for all the lookups of one overview


def _clean_environment() -> dict:
    """The environment git runs in, see `gitrun.clean_environment`."""
    from tabstop.core import gitrun

    return gitrun.clean_environment()


def _own_git_directory(root: str, timeout: float) -> bool:
    """Whether git finds a usable repository for the root, see `gitrun.owns_repository`, within
    `timeout` seconds."""
    from tabstop.core import gitrun

    return gitrun.owns_repository(root, timeout=timeout)


def _bounded_log(root: str, room: float) -> str | None:
    """Run `git log -1` in `root` within `room` seconds, killing the whole process group on a
    timeout; None when it cannot answer."""
    import os
    import signal
    import subprocess

    from tabstop.core import gitrun

    try:
        process = subprocess.Popen(
            gitrun.command(
                root,
                "log",
                "-1",
                # A Unix time, since git 2.45 writes UTC as Z, which Python 3.10 cannot read
                "--format=%h%x00%s%x00%ct",
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            env=_clean_environment(),
            start_new_session=True,
        )
        out, _ = process.communicate(timeout=room)
    except subprocess.TimeoutExpired:
        try:
            if hasattr(os, "killpg"):  # Windows has no process groups
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except (OSError, AttributeError):
            process.kill()
        process.communicate()
        return None
    except OSError:
        return None
    return out if process.returncode == 0 else None


def last_commit(root: str, deadline: float | None = None) -> dict | None:
    """The newest commit of the repository that holds the folder `root`, or None.

    A project inside a repository shows that repository's commit, as git discovers it, unless the
    repository is the home folder's own or holds it (see `gitrun.toplevel`), when there is none.
    One `git log -1` shows it. The answer is whole or None: a failure, a timeout, an empty
    repository, a spent budget (`deadline`, a time.monotonic() value) or output that does not
    parse all give None.
    """
    import time

    room = LAST_COMMIT_TIMEOUT
    if deadline is not None:
        room = min(room, deadline - time.monotonic())
    if not root or room <= 0 or not Path(root).is_dir() or not _own_git_directory(root, room):
        return None
    if deadline is not None:  # the repository check spent some of the budget
        room = min(room, deadline - time.monotonic())
        if room <= 0:
            return None
    fields = (_bounded_log(root, room) or "").rstrip("\n").split("\x00")
    if len(fields) != 3 or not SHA.fullmatch(fields[0]) or not fields[2].isdigit():
        return None
    try:
        at = datetime.fromtimestamp(int(fields[2]), timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None
    return {"sha": fields[0], "subject": printable(" ".join(fields[1].split())), "at": at}


def last_commit_of(db, root: str, deadline: float | None = None) -> dict | None:
    """The one lookup the overview and status share: the root itself must be an authorized folder
    (not only a descendant of it), then `last_commit` answers whole or not at all."""
    if (
        not root
        or not db.execute("SELECT 1 FROM allowed_folders WHERE cwd = ? LIMIT 1", (root,)).fetchone()
    ):
        return None
    return last_commit(root, deadline)


def latest_commits(folder: str, most: int | None) -> tuple[list[dict], int]:
    """Return the newest commits and how many there are in all.

    Nothing when git cannot answer, because the screen then omits the section instead of guessing.
    """
    if not folder or not Path(folder).is_dir():
        return [], 0
    count = git_output(folder, "rev-list", "--count", "--first-parent", "HEAD")
    log = git_output(
        folder, "log", "-z", "--first-parent", LOG_FORMAT, *([f"-n{most}"] if most else [])
    )
    rows = []
    for record in (log or "").split("\0"):
        fields = record.split("\x1f", 2)
        if len(fields) == 3 and SHA.fullmatch(fields[0]):
            at = (
                datetime.fromtimestamp(int(fields[1]), timezone.utc).isoformat()
                if fields[1].isdigit()
                else ""
            )
            rows.append(
                {"sha": fields[0], "subject": printable(" ".join(fields[2].split())), "at": at}
            )
    return rows, int(count) if count and count.strip().isdigit() else len(rows)


def uncommitted(folder: str) -> int | None:
    """The count of uncommitted files, or None when git cannot say, as when the repository's
    config names a filter program."""
    dirty = git_output(folder, "status", "--porcelain")
    return None if dirty is None else len(dirty.splitlines())


def unborn(folder: str) -> bool | None:
    """Whether the branch has no commit yet. None when git did not say, as when a check failed or
    ran out of time."""
    import subprocess

    from tabstop.core import gitrun

    try:
        branch = gitrun.run(folder, "symbolic-ref", "-q", "HEAD", check=False)
        if branch.returncode:
            return False if branch.returncode == 1 else None  # 1 is a detached HEAD
        head = gitrun.run(folder, "rev-parse", "--verify", "-q", "HEAD", check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: False, 1: True}.get(head.returncode)


def repo_since(folder: str, since: str, with_files: bool = True) -> tuple[int, int, str]:
    """Return commits since a note, uncommitted files, and what could not be known.

    The last part is "no commits yet", "commits unknown" or "git unknown", or empty. A folder that
    is in no repository says nothing about git. A repository git must not be asked, as the home
    folder's own or one whose config names a filter program, says "git unknown" once.
    """
    if not folder or not since or not Path(folder).is_dir():
        return 0, 0, "commits unknown"
    import subprocess

    from tabstop.core import gitrun

    # with_files False counts no file, for a card that warns about them on their own line
    try:
        gitrun.toplevel(folder)
        gitrun.check_filters(folder)
    except gitrun.NotRepository:
        return 0, 0, ""
    except (OSError, subprocess.SubprocessError):  # refused, unsafe or too slow
        return 0, 0, "git unknown"

    def count(why: str) -> tuple[int, int, str]:
        if not with_files:
            return 0, 0, why
        files = uncommitted(folder)
        if files is None:
            return 0, 0, "uncommitted files unknown" if not why else why + ", files unknown"
        return 0, files, why

    empty = unborn(folder)
    if empty:
        return count("no commits yet")
    # a count, so no subject is ever read
    found = git_output(
        folder, "rev-list", "--count", "--first-parent", f"--since={since}", "HEAD", "--"
    )
    commits = (found or "").strip()
    if (
        empty is None
        or not commits.isdigit()
        or git_output(folder, "rev-parse", "--abbrev-ref", "HEAD") is None
    ):
        return count("commits unknown")
    _none, files, why = count("")
    return int(commits), files, why


def branch_of(root: str) -> str | None:
    """Give the checked-out branch as git reports it now, or None when there is no checkout."""
    if not root or not Path(root).is_dir():
        return None
    branch = git_output(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch is None:  # a branch with no commit yet still has a name
        branch = git_output(root, "symbolic-ref", "--short", "-q", "HEAD")
    return printable(branch.strip()) if branch is not None and branch.strip() else None


def changes_of(root: str) -> tuple[str, str]:
    """The branch and how many files are uncommitted, as the two words a header shows. Both are
    empty without a checkout, and the second is empty when nothing is uncommitted."""
    branch = branch_of(root)
    dirty = git_output(root, "status", "--porcelain") if branch else None
    if dirty is None or branch is None:
        return "", ""
    count = len(dirty.splitlines())
    return branch, f"{counted(count, 'file')} not committed" if count else ""


def commit_rows(folder: str, since: str, until: str = "") -> list[dict]:
    """Return the commits on the checkout's branch from `since` up to, not including, `until`."""
    if not folder or not Path(folder).is_dir():
        return []
    log = git_output(
        folder,
        "log",
        "-z",
        "--first-parent",
        LOG_FORMAT,
        f"--since={since}",
        *([f"--until={until}"] if until else []),
    )
    before = isotime.parse(until).timestamp() if until else None
    rows = []
    for record in (log or "").split("\0"):
        fields = record.split("\x1f", 2)
        if (
            len(fields) == 3
            and SHA.fullmatch(fields[0])
            and fields[1].isdigit()
            and (before is None or int(fields[1]) < before)
        ):
            rows.append({"sha": fields[0], "subject": printable(" ".join(fields[2].split()))})
    return rows


def changed_text(root: str) -> str:
    """Say how many files are uncommitted and on which branch, or nothing without a checkout."""
    branch = branch_of(root)
    dirty = git_output(root, "status", "--porcelain") if branch else None
    if dirty is None:
        return ""
    files = (
        counted(len(dirty.splitlines()), "uncommitted file") if dirty else "no uncommitted files"
    )
    return f"{files} on {branch}"

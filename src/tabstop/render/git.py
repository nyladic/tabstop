"""What git says about a project's checkout, always read live and never stored."""

import re
from datetime import datetime, timezone
from pathlib import Path

from tabstop.core.viewtypes import View

from .text import counted, printable

LOG_FORMAT = "--format=%h%x1f%ct%x1f%s"
SHA = re.compile("[0-9a-f]{7,64}")


def git_output(folder: str, *args: str) -> str | None:
    """Run one git command, or return None when it cannot answer."""
    import subprocess  # not on the hook path

    try:
        return subprocess.run(
            ["git", "-C", folder, *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=2,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None


LAST_COMMIT_TIMEOUT = 1.0  # seconds for one lookup
LAST_COMMIT_BUDGET = 1.5  # seconds for all the lookups of one overview


def _clean_environment(root: str) -> dict:
    """The environment git runs in: every GIT_* variable is removed, since any of them can change
    which repository git reads or what it shows, and git is told not to look above the root's
    parent."""
    import os

    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(Path(root).parent)
    return env


def _own_git_directory(root: str) -> bool:
    """Whether the root holds a real `.git` directory of its own: not a symlink, not a gitfile (a
    worktree's pointer), which could lead outside the folder."""
    import os
    import stat

    try:
        return stat.S_ISDIR(os.lstat(os.path.join(root, ".git")).st_mode)
    except OSError:
        return False


def _bounded_log(root: str, room: float) -> str | None:
    """Run `git log -1` in `root` within `room` seconds, killing the whole process group on a
    timeout; None when it cannot answer."""
    import os
    import signal
    import subprocess

    try:
        process = subprocess.Popen(
            [
                "git",
                "--no-pager",
                "-C",
                root,
                "-c",
                "log.showSignature=false",
                "log",
                "-1",
                # A Unix time, since git 2.45 writes UTC as Z, which Python 3.10 cannot read
                "--format=%h%x00%s%x00%ct",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            text=True,
            errors="replace",
            env=_clean_environment(root),
            start_new_session=True,
        )
        out, _ = process.communicate(timeout=room)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            process.kill()
        process.communicate()
        return None
    except OSError:
        return None
    return out if process.returncode == 0 else None


def last_commit(root: str, deadline: float | None = None) -> dict | None:
    """The newest commit of the repository whose own folder is `root`, or None.

    One `git log -1`, with the root's parent as git's ceiling so a folder inside another repository
    never finds it. The answer is whole or None: a failure, a timeout, an empty repository, a spent
    budget (`deadline`, a time.monotonic() value) or output that does not parse all give None.
    """
    import time

    room = LAST_COMMIT_TIMEOUT
    if deadline is not None:
        room = min(room, deadline - time.monotonic())
    if not root or room <= 0 or not Path(root).is_dir() or not _own_git_directory(root):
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
    before = datetime.fromisoformat(until).timestamp() if until else None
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


def uncommitted(folder: str) -> int:
    dirty = git_output(folder, "status", "--porcelain")
    return len(dirty.splitlines()) if dirty else 0


def repo_since(folder: str, since: str) -> tuple[int, int, str]:
    """Return commits since a note, uncommitted files, and what could not be known.

    The last part is "no commits yet" or "commits unknown", or empty.
    """
    if not folder or not since or not Path(folder).is_dir():
        return 0, 0, "commits unknown"
    if (
        git_output(folder, "symbolic-ref", "-q", "HEAD") is not None
        and git_output(folder, "rev-parse", "--verify", "-q", "HEAD") is None
    ):
        return 0, uncommitted(folder), "no commits yet"
    log = git_output(folder, "log", "--oneline", "--first-parent", f"--since={since}")
    if git_output(folder, "rev-parse", "--abbrev-ref", "HEAD") is None or log is None:
        return 0, uncommitted(folder), "commits unknown"
    return len(log.splitlines()), uncommitted(folder), ""


def commits_after(seen: View, project: str, since: str) -> int | None:
    """Count the commits after a moment, or None when there is no checkout with a commit."""
    root = seen.roots.get(project, "")
    if (
        root
        and Path(root).is_dir()
        and git_output(root, "rev-parse", "--verify", "-q", "HEAD") is not None
    ):
        return len(commit_rows(root, since))
    return None


def branch_of(root: str) -> str | None:
    """Give the checked-out branch as git reports it now, or None when there is no checkout."""
    if not root or not Path(root).is_dir():
        return None
    branch = git_output(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch is None:  # a branch with no commit yet still has a name
        branch = git_output(root, "symbolic-ref", "--short", "-q", "HEAD")
    return printable(branch.strip()) if branch is not None and branch.strip() else None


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

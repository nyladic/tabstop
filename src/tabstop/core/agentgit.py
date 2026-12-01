"""What git says about the files a run edited: read-only, once per worktree, never a verdict."""

import os
import subprocess
from datetime import timedelta

from tabstop.core import gitrun

TIMEOUT = 2
ENV = {"GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}


class Unknown(Exception):
    """Git cannot answer for a worktree; `reason` is the closed code the view shows."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Tree:
    """One worktree, asked once: its uncommitted paths and its recent first-parent commits."""

    def __init__(self, worktree: str, since):
        self.reason = None
        self.dirty: set[str] = set()
        self.log: list[tuple[str, float, list[str]]] = []
        self.worktree = worktree
        try:
            self._ask(since)
        except Unknown as unknown:
            self.reason = unknown.reason

    def _ask(self, since) -> None:
        if not self.worktree:
            raise Unknown("not-git")
        if not os.path.isdir(self.worktree):
            raise Unknown("worktree-removed")
        status = self._git("status", "--porcelain", "-z", "--no-renames", "-uall")
        self.dirty = {entry[3:] for entry in status.split("\0") if len(entry) > 3}
        start = (since - timedelta(days=1)).isoformat()
        log = self._git(
            "log",
            "-z",
            "--first-parent",
            f"--since={start}",
            "--name-only",
            "--format=%x00%x00%h %at",
            check=False,
        )
        self.log = _commits(log)

    def _git(self, *args, check: bool = True, stdin: str | None = None) -> str:
        try:
            done = gitrun.run(
                self.worktree,
                *args,
                timeout=TIMEOUT,
                check=False,
                extra_env=ENV,
                stdin=stdin,
            )
        except gitrun.UnsafeConfig as error:
            raise Unknown("unsafe-config") from error
        except FileNotFoundError as error:
            raise Unknown("not-git") from error
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Unknown("git-timeout") from error
        if done.returncode and check:
            raise Unknown("not-git")
        return done.stdout if not done.returncode else ""

    def exist(self, shas: list[str]) -> dict[str, bool]:
        """Which of these commits the worktree's repository still has."""
        if self.reason or not shas:
            return dict.fromkeys(shas, False)
        try:
            out = self._git(
                "cat-file", "--batch-check", stdin="".join(f"{s}^{{commit}}\n" for s in shas)
            )
        except Unknown:
            return dict.fromkeys(shas, False)
        return {sha: " commit " in line for sha, line in zip(shas, out.splitlines(), strict=False)}


def _commits(log: str) -> list[tuple[str, float, list[str]]]:
    """Read `git log -z --name-only` written with the format `%x00%x00%h %at`. Each commit opens
    with two empty pieces and then its head. A path is never empty, since a name cannot hold a NUL,
    so two empty pieces in a row mark a head whatever bytes a path starts with. Git puts one
    newline before a commit's first path, and that one goes, never more."""
    found: list[tuple[str, float, list[str]]] = []
    empties, first = 0, False
    for piece in log.split("\0"):
        if not piece:
            empties += 1
        elif empties >= 2:
            sha, _, stamp = piece.partition(" ")
            try:
                at = float(stamp or 0)
            except ValueError:
                at = 0.0
            found.append((sha, at, []))
            first, empties = True, 0
        else:
            empties = 0
            if found:
                found[-1][2].append(piece.removeprefix("\n") if first else piece)
                first = False
    return found


def changes(tree: Tree, edited: dict[str, float]) -> dict:
    """The git facts for edited paths, given as path -> epoch seconds of its last good edit."""
    if tree.reason:
        return {
            "known": False,
            "reason": tree.reason,
            "uncommitted": None,
            "later_commits": None,
            "files_touched": None,
        }
    later, touched = [], set()
    for sha, at, files in tree.log:
        mine = sorted(name for name in files if name in edited and at > edited[name])
        if mine:
            later.append({"sha": sha, "files": mine})
            touched.update(mine)
    return {
        "known": True,
        "reason": None,
        "uncommitted": sorted(tree.dirty & edited.keys()),
        "later_commits": later,
        "files_touched": len(touched),
    }

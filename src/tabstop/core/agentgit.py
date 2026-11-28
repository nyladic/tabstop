"""What git says about the files a run edited: read-only, once per worktree, never a verdict."""

import os
import subprocess
from datetime import timedelta

TIMEOUT = 2
ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}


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
            "--first-parent",
            f"--since={start}",
            "--name-only",
            "--format=%x01%h %at",
            check=False,
        )
        self.log = [_commit(chunk) for chunk in log.split("\x01") if chunk.strip()]

    def _git(self, *args, check: bool = True, stdin: str | None = None) -> str:
        try:
            done = subprocess.run(
                ["git", "-C", self.worktree, *args],
                capture_output=True,
                text=True,
                env=ENV,
                timeout=TIMEOUT,
                input=stdin,
                errors="replace",
            )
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


def _commit(chunk: str) -> tuple[str, float, list[str]]:
    head, *names = chunk.splitlines()
    sha, _, stamp = head.partition(" ")
    return sha, float(stamp or 0), [name for name in names if name]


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

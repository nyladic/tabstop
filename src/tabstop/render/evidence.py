"""The two lines of the session-start card that say what is verified: the latest recorded test run
and what git warns about in the session's own checkout. Nothing here is stored."""

import os
import re
import sqlite3
import subprocess
from pathlib import Path

from tabstop.core import gitrun, projects, proof, readctx, testruns, textclean
from tabstop.core.clock import at_stamp
from tabstop.core.testparse import display_command
from tabstop.hooks.guard import record_hook_failure

from .testview import result_word
from .text import counted

CARD_GIT_SECONDS = 1.0  # for all the git calls of one card
COMMAND_CHARS = 120
RUN_START = "Latest recorded test run"
RUNS_PARKED = "Latest test run unknown, older runs are still being checked."
RUN_UNKNOWN = "Latest test run unknown."
GIT_UNKNOWN = "! Git state unknown, so check for uncommitted and unpushed work."
STATUS_LINE = re.compile(r"[ MTADRCU?!]{2} .")
# by the instant, since the stored text of two times does not sort as the times do
LATEST_SQL = (
    "SELECT id, ref, at, command, result FROM test_runs INDEXED BY tests_time "
    f"WHERE project = ? AND hidden = 0 AND {testruns.ALLOWED} "
    "ORDER BY julianday(at) DESC, id DESC LIMIT 1"
)


class Evidence:
    """What one session start says from evidence, and what it must look at again before printing."""

    def __init__(self, folder: str):
        self.folder = folder
        self.budget = gitrun.Budget(CARD_GIT_SECONDS)
        self.run: tuple | None = None
        self.shown = False
        self.generations: tuple = ()

    def start(self, snapshot) -> None:
        """Begin one render. The budget is kept, so a second render gets only what is left."""
        self.run, self.shown = None, False
        self.generations = (snapshot.scope_generation, snapshot.ignore_generation)

    def lines(self, db: sqlite3.Connection, project: str) -> list[str]:
        found = [self._run_line(db, project), self._git_line(db, project)]
        lines = [line for line in found if line]
        self.shown = bool(lines)
        return lines

    def current(self, db: sqlite3.Connection, context: str) -> str:
        """The context as it may still be printed. Empty when the scope or the ignores changed
        since the render, and without the run line when its run is gone or hidden."""
        if not context or not self.shown:
            return context
        if readctx.fresh_generations(db) != self.generations:
            return ""
        if self.run is None:
            return context
        try:
            held = db.execute(
                "SELECT 1 FROM test_runs WHERE id = ? AND ref = ? AND hidden = 0", self.run
            ).fetchone()
        except sqlite3.Error:
            record_hook_failure("test run")
            held = None
        if held:
            return context
        return "\n".join(x for x in context.split("\n") if not x.startswith(RUN_START + " "))

    def _run_line(self, db: sqlite3.Connection, project: str) -> str:
        try:
            if proof.waiting(db):
                return RUNS_PARKED
            testruns.allow_folders(db)
            row = db.execute(LATEST_SQL, (project,)).fetchone()
            if row is None:
                return ""
            command = textclean.clean(display_command(row["command"]), "COMMAND")
            command = " ".join(command.split())  # masked whole first, then one line, then cut
            if len(command) > COMMAND_CHARS:
                command = command[: COMMAND_CHARS - 1] + "…"
            self.run = (row["id"], row["ref"])
            word = result_word(row["result"])
            return f"{RUN_START} {word} {at_stamp(row['at'])}, from `{command}`."
        except Exception:
            record_hook_failure("test run")
            return RUN_UNKNOWN

    def _git_line(self, db: sqlite3.Connection, project: str) -> str:
        try:
            root = _checkout(db, self.folder, project)
            if not root:
                return ""
            with gitrun.bounded(self.budget):
                return _warnings(root)
        except Exception:
            record_hook_failure("git warnings")
            return GIT_UNKNOWN


def _checkout(db: sqlite3.Connection, folder: str, project: str) -> str:
    """The top of the session's own checkout, found from the files alone, when it belongs to the
    card's project and the snapshot admits it. Empty otherwise, and then git is not started."""
    facts = projects.snapshot_facts(db)
    path = Path(facts.realpath(folder) if facts else os.path.realpath(folder))
    for top in (path, *path.parents):
        if (top / ".git").is_dir() or (top / ".git").is_file():
            break
    else:
        return ""
    root = str(top)
    if root in projects.broad_places() or not projects.snapshot_admits(db, root):
        return ""
    owner = projects.attribute(root, "", facts, db=db)
    return root if projects.project_id(owner) == project else ""


def _ask(root: str, *args: str) -> subprocess.CompletedProcess | None:
    """One git answer, or None when git could not be asked or did not finish."""
    try:
        return gitrun.run(root, *args, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _uncommitted(root: str) -> int | None:
    done = _ask(root, "status", "--porcelain")
    if done is None or done.returncode:
        return None
    rows = done.stdout.splitlines()
    return len(rows) if all(STATUS_LINE.match(row) for row in rows) else None


def _unpushed(root: str, attached: bool) -> int | None:
    """The commits on no remote branch. None when unknown, and 0 with nothing to compare with."""
    done = _ask(root, "rev-list", "--count", "HEAD", "--not", "--remotes")
    if done is None:
        return None
    if done.returncode:
        head = _ask(root, "rev-parse", "--verify", "-q", "HEAD")
        unborn = attached and head is not None and head.returncode == 1
        return 0 if unborn else None
    count = done.stdout.strip()
    if not count.isdigit():
        return None
    if int(count):
        remote = _ask(root, "for-each-ref", "--count=1", "--format=%(refname)", "refs/remotes")
        if remote is None or remote.returncode:
            return None
        if not remote.stdout.strip():
            return 0
    return int(count)


def _warnings(root: str) -> str:
    """One line of what is true and what is unknown in a checkout, empty when all is clean."""
    try:
        if str(gitrun.toplevel(root)) != root:
            return GIT_UNKNOWN
    except (OSError, subprocess.SubprocessError):
        return GIT_UNKNOWN
    files = _uncommitted(root)
    head = _ask(root, "symbolic-ref", "-q", "HEAD")
    attached = head is not None and not head.returncode and head.stdout.startswith("refs/")
    detached = head is not None and head.returncode == 1
    commits = _unpushed(root, attached)
    parts, unknown = [], []
    if files is None:
        unknown.append("Uncommitted files unknown.")
    elif files:
        parts.append(counted(files, "uncommitted file"))
    if commits is None:
        unknown.append("Unpushed commits unknown.")
    elif commits:
        parts.append(f"{counted(commits, 'commit')} on no remote branch")
    if detached:
        parts.append("a detached HEAD")
    elif not attached:
        unknown.append("Detached HEAD unknown.")
    if len(unknown) == 3:
        return GIT_UNKNOWN
    if not parts:
        return " ".join(["! Git could not check everything.", *unknown]) if unknown else ""
    listed = ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0]
    return " ".join([f"! Git shows {listed}.", *unknown])

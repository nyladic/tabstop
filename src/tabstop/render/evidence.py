"""The two lines of the session-start card that say what is verified: the latest recorded test run
and what git warns about in the session's own checkout. Nothing here is stored."""

import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import TypeGuard

from tabstop.core import factbook, gitrun, projects, proof, testruns
from tabstop.core.clock import at_stamp
from tabstop.hooks.guard import proof_line, record_hook_failure

from .git import repo_since, unborn
from .testview import result_word
from .text import counted, printable

CARD_GIT_SECONDS = 1.0  # for all the git calls of one card
COMMAND_CHARS = 120
CARD_CHARS = 2000  # for the card and every notice, in every branch of the hook
NOTICE_CHARS = 1200  # of those for the notices, so a card keeps its room
NOT_ALL = "Some lines are not shown."
RUN_START = "Latest recorded test run"
RUNS_PARKED = "Latest test run unknown, older runs are still being checked."
RUN_UNKNOWN = "Latest test run unknown."
GIT_UNKNOWN = "! Git state unknown, so check for uncommitted and unpushed work."
STATUS_LINE = re.compile(r"[ MTADRCU?!]{2} .")
# one statement, so the generations and the runs are read at one moment. The plus keeps the lookup
# on the refs, where the project's index would walk every run
CURRENT_SQL = (
    "SELECT COALESCE((SELECT value FROM meta WHERE key = 'scope_generation'), 0), "
    "COALESCE((SELECT value FROM meta WHERE key = 'ignore_generation'), 0), "
    "json_group_array(ref) FROM test_runs "
    f"WHERE ref IN (SELECT value FROM json_each(?)) AND +project = ? AND {factbook.visible()}"
)


class Backed(str):
    """A line of evidence, with the refs of the stored runs it rests on. It is cut only when
    nothing else is left to cut."""

    refs: tuple

    def __new__(cls, text: str, refs=()):
        line = super().__new__(cls, text)
        line.refs = tuple(refs)
        return line


def _held(line: str) -> TypeGuard[Backed]:
    return isinstance(line, Backed)


def printable_body(parts: list[str]) -> list[str]:
    """The parts as printable lines, a line of evidence keeping its runs."""
    body = []
    for part in parts:
        for line in part.split("\n"):
            shown = printable(line)
            body.append(Backed(shown, part.refs) if isinstance(part, Backed) else shown)
    return body


def capped(lines: list[str], limit: int = CARD_CHARS) -> str:
    """The lines as one text of at most `limit` characters, the last step of what a hook says.

    Whole lines go first, from the end, never the first line or evidence. Then the longest line
    is shortened, evidence last, until the text fits.
    """
    lines = list(lines)
    if len("\n".join(lines)) <= limit:
        return "\n".join(lines)
    while len("\n".join([*lines, NOT_ALL])) > limit:
        at = next((i for i in range(len(lines) - 1, 0, -1) if not _held(lines[i])), None)
        if at is None:
            break
        del lines[at]
    lines.append(NOT_ALL)
    while (over := len("\n".join(lines)) - limit) > 0:
        rank = [(not _held(line), len(line), i) for i, line in enumerate(lines)]
        _, size, at = max(one for one in rank if one[1] > 1)
        lines[at] = lines[at][: max(size - over - 1, 0)] + "…"
    return "\n".join(lines)


class Evidence:
    """What one session start says from evidence, and what it must look at again before printing."""

    def __init__(self, folder: str):
        self.folder = folder
        self.budget = gitrun.Budget(CARD_GIT_SECONDS)
        self.generations: tuple = ()
        self.start(None)

    def start(self, snapshot) -> None:
        """Begin one render. The budget is kept, so a second render gets only what is left."""
        self.project = ""
        self.card_lines: list[str] = []  # the card as lines, before they are joined
        self.body: list[str] = []  # what the cap is given, before it cuts anything
        self.tail = ""  # what follows the capped body
        self.checkout: str | None = ""  # None when git or its files could not be read
        self.shown = False
        if snapshot:
            self.generations = (snapshot.scope_generation, snapshot.ignore_generation)

    def proof_line(self, db: sqlite3.Connection, project: str) -> str:
        self.project = project
        refs: list[str] = []
        line = proof_line(db, project, refs=refs)
        self.shown = self.shown or bool(line)
        return Backed(line, refs) if line else ""

    def lines(self, db: sqlite3.Connection, project: str) -> list[str]:
        self.project = project
        found = [self._run_line(db, project), self._git_line(db, project)]
        # the run line arrives with its run, and the others rest on none
        lines: list[str] = [x if isinstance(x, Backed) else Backed(x) for x in found if x]
        self.shown = self.shown or bool(lines)
        return lines

    def since(self, since: str) -> tuple[int, int, str]:
        """The commits since a moment in the same admitted checkout the warnings are about."""
        if not self.checkout:
            return 0, 0, "" if self.checkout == "" else "git unknown"
        with gitrun.bounded(self.budget):
            return repo_since(self.checkout, since, with_files=False)

    def text(self, body: list[str]) -> str:
        """The capped body and what follows it."""
        return "\n".join([capped(body), self.tail])

    def current(self, db: sqlite3.Connection, context: str) -> str:
        """The context as it may still be printed. Empty when the scope or the ignores changed
        since the render. A line is dropped when a run it rests on is gone, hidden or filed under
        another project, and the cap is applied to what is left."""
        if not context or not self.shown:
            return context
        asked = sorted({ref for line in self.body if _held(line) for ref in line.refs})
        try:
            row = db.execute(CURRENT_SQL, (json.dumps(asked), self.project)).fetchone()
        except sqlite3.Error:
            record_hook_failure("test run")
            return ""
        if (row[0], row[1]) != self.generations:
            return ""
        held = set(json.loads(row[2]))
        kept = [x for x in self.body if not _held(x) or held.issuperset(x.refs)]
        return context if len(kept) == len(self.body) else self.text(kept)

    def _run_line(self, db: sqlite3.Connection, project: str) -> str:
        try:
            if proof.waiting(db):
                return RUNS_PARKED
            row = testruns.latest(db, project)
            if row is None:
                return ""
            command = " ".join(row["shown"].split())  # masked whole first, then one line, then cut
            if len(command) > COMMAND_CHARS:
                command = command[: COMMAND_CHARS - 1] + "…"
            word = result_word(row["result"])
            line = f"{RUN_START} {word} {at_stamp(row['at'])}, from `{command}`."
            return Backed(line, (row["ref"],))
        except Exception:
            record_hook_failure("test run")
            return RUN_UNKNOWN

    def _git_line(self, db: sqlite3.Connection, project: str) -> str:
        try:
            self.checkout = None
            with gitrun.bounded(self.budget):
                self.checkout = _checkout(db, self.folder, project)
                if self.checkout:
                    return _warnings(self.checkout)
            return "" if self.checkout == "" else GIT_UNKNOWN
        except Exception:
            record_hook_failure("git warnings")
            self.checkout = None
            return GIT_UNKNOWN


def _checkout(db: sqlite3.Connection, folder: str, project: str) -> str | None:
    """The one checkout every git read of the card goes to: the top of the session's own, when it
    belongs to the card's project and the snapshot admits it. It is found and admitted from the
    files alone, then git must name the same top. Empty when there is none to read, and None when
    its pointer or git could not be read."""
    facts = projects.snapshot_facts(db)
    path = Path(facts.realpath(folder) if facts else os.path.realpath(folder))
    for top in (path, *path.parents):
        if os.path.lexists(top / ".git"):
            break
    else:
        return ""
    root = str(top)
    if root in projects.broad_places() or not projects.snapshot_admits(db, root):
        return ""
    owner = projects.attribute(root, "", facts, db=db)
    if projects.project_id(owner) != project:
        return ""
    if not (top / ".git").is_dir() and not projects.git_file_root(root):
        return None
    try:
        return root if str(gitrun.toplevel(root)) == root else None
    except (OSError, subprocess.SubprocessError):
        return None


def _ask(root: str, *args: str) -> subprocess.CompletedProcess | None:
    """One git answer, or None when git could not be asked or did not finish."""
    try:
        return gitrun.run(root, *args, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _uncommitted(root: str) -> int | None:
    done = _ask(root, "status", "--porcelain", "--untracked-files=all")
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
        return 0 if attached and unborn(root) else None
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

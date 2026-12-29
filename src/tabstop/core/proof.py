"""Whether a recorded passing test run started after the last recorded Claude Code edit of code.

Evidence from stored rows only. It does not know that an edit succeeded, that nothing else changed
a file, or which tests ran. The hooks import this module, so it loads nothing but sqlite3.
"""

import fnmatch
import sqlite3
from dataclasses import dataclass, field

from tabstop.core import factbook, textclean
from tabstop.core.clock import at_stamp
from tabstop.core.factbook import FAILED, PASSED, visible
from tabstop.render.text import printable

SHOWN = 3
NEVER = -1e9  # earlier than any run, so that every parseable edit is later
ISO = "strftime('%Y-%m-%dT%H:%M:%SZ', at)"
HIDDEN = factbook.HIDDEN
# An edit outside the project folder never counts: it cannot make tests stale or unrun.
EDITS = f"{HIDDEN} AND outside = 0"
# The maintainer's rule (2026-11-25): "docs-only edits shouldn't count as needing tests". A file is
# documentation by its file ending, compared without case. One narrow exception, chosen after a
# review found `requirements.txt` edits never made tests stale. A `.txt` file that is a build or
# dependency list (requirements*.txt, constraints*.txt, CMakeLists.txt) or sits under a folder
# named tests, fixtures, testdata, requirements or constraints is code. This is the one list, and
# the receipt's docs count uses it too. An edit with no stored path is code.
DOC_ENDINGS = (".md", ".markdown", ".mdx", ".rst", ".txt", ".adoc")
TEXT_CODE_NAMES = ("requirements*.txt", "constraints*.txt", "cmakelists.txt")
TEXT_CODE_FOLDERS = ("tests", "fixtures", "testdata", "requirements", "constraints")
# SQLite folds only ASCII letters, so the Python side folds the same letters and no others.
_ASCII_LOWER = {code: code + 32 for code in range(ord("A"), ord("Z") + 1)}
_SLASHED = "('/' || lower(replace(COALESCE(path, ''), '\\', '/')))"
_BASENAME = f"substr({_SLASHED}, length(rtrim({_SLASHED}, replace({_SLASHED}, '/', ''))) + 1)"
_TEXT_CODE = (
    "("
    + " OR ".join(
        [f"{_BASENAME} LIKE '{name.replace('*', '%')}'" for name in TEXT_CODE_NAMES]
        + [f"{_SLASHED} LIKE '%/{folder}/%'" for folder in TEXT_CODE_FOLDERS]
    )
    + ")"
)
_ENDING = "(" + " OR ".join(f"lower(COALESCE(path, '')) LIKE '%{e}'" for e in DOC_ENDINGS) + ")"
IS_DOC = "(" + _ENDING + " AND NOT (lower(COALESCE(path, '')) LIKE '%.txt' AND " + _TEXT_CODE + "))"
CODE = f"{EDITS} AND NOT {IS_DOC}"  # the edits a passing run must follow
DOCS = f"{EDITS} AND {IS_DOC}"  # still edits everywhere else, but they need no run


def is_doc(path: str | None) -> bool:
    """The same rule as IS_DOC for one stored path. No path is code."""
    low = (path or "").translate(_ASCII_LOWER).replace("\\", "/")
    if not low.endswith(DOC_ENDINGS):
        return False
    if low.endswith(".txt"):
        *folders, name = low.split("/")
        if any(folder in TEXT_CODE_FOLDERS for folder in folders):
            return False
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in TEXT_CODE_NAMES):
            return False
    return True


EXIT = {"none": 0, "ok": 0, "failed": 1, "stale": 1, "unrun": 1, "checking": 2}
CHECKING = "older test runs are still being checked"
UPGRADED = "no test runs recorded since the upgrade"


def waiting(db: sqlite3.Connection) -> bool:
    """Whether test runs an older Tabstop filed still wait for the background reader to check the
    folder they ran in. A waiting run may belong to any project, so until none waits no project's
    tests can be told."""
    from tabstop.store.meta import PARKED

    # the literal matches the tests_parked and work_parked indexes, which a bound value would miss
    return any(
        db.execute(f"SELECT 1 FROM {table} WHERE hidden = {int(PARKED)} LIMIT 1").fetchone()
        for table in ("test_runs", "work")
    )


@dataclass
class Proof:
    state: str = "none"
    upgraded: bool = False  # unrun, and older runs from before the update could not be checked
    edits: int = 0
    files: list = field(default_factory=list)
    more: int = 0
    edited_at: str | None = None
    run_at: str | None = None
    passed_at: str | None = None
    has_pass: bool = False
    failed: list = field(default_factory=list)  # names of the failing tests, when known
    touched: list = field(
        default_factory=list
    )  # every named file the sentence counts, newest first
    unnamed: int = 0  # the edits among `edits` (since the last pass) that have no stored path
    changed: bool = False  # something the state rests on arrived inside the window given to read
    docs: int = 0  # docs edits after the last pass (all of them with no pass); they need no run
    only_docs: bool = False  # docs were edited and code never was, whatever a pass covered
    refs: list = field(default_factory=list)  # the runs the state rests on

    @property
    def proven(self) -> bool:
        return self.state == "ok"


def read(db: sqlite3.Connection, project: str, window: tuple[int, int] | None = None) -> Proof:
    """Pair the project's edits with its test runs. Needs `allowed_folders` loaded.

    With a window (cursor, top], `changed` says whether the state became worth saying: an edit the
    newest run does not cover arrived inside it, or a run that settled or was corrected turned it
    failed. A run that leaves the state stale is not news.
    """
    found = Proof()
    if waiting(db):
        found.state = "checking"  # no verdict until the older runs are filed where they ran
        return found
    total = db.execute(f"SELECT COUNT(*) FROM work WHERE {CODE}", (project,)).fetchone()[0]
    best = factbook.tied_runs(db, project, PASSED, window)
    if not total and best is None and _has_away_edits(db, project):
        # its only edits are from before the update and could not be checked, so no run can be
        # said to be needed or not, and it asks for one rather than pass
        found.state, found.upgraded = "unrun", True
        return found
    if not total:
        found.docs = _uncovered(db, project, best, window, DOCS)[0]
        found.only_docs = bool(
            db.execute(f"SELECT 1 FROM work WHERE {DOCS} LIMIT 1", (project,)).fetchone()
        )
        return found
    found.edited_at = _newest_edit(db, project)
    last = factbook.tied_runs(db, project, (*PASSED, *FAILED), window)
    if last:
        found.run_at = last["at"]
    if best:
        found.passed_at, found.has_pass = best["at"], True
    found.refs = [ref for runs in (last, best) if runs for ref in runs["refs"]]
    found.edits, names, _ = _uncovered(db, project, best, window)
    found.docs = _uncovered(db, project, best, window, DOCS)[0]
    found.unnamed = names.pop(None, 0)
    found.touched = sorted(names, key=lambda name: (-names[name], name))
    found.files, found.more = found.touched[:SHOWN], max(0, len(found.touched) - SHOWN)
    uncovered, _, fresh = _uncovered(db, project, last, window)
    if not last:
        found.state = "unrun"
        found.upgraded = _has_away_runs(db, project)
    elif uncovered:
        found.state = "stale"
        found.changed = fresh
    else:
        found.state = "failed" if last["failed"] else "ok"
        found.failed = last["names"] if last["failed"] else []
        found.changed = bool(last["moved"])
    if found.state != "stale":
        found.files, found.more = [], 0
    if found.state not in ("stale", "unrun"):
        found.touched = []  # unnamed stays: it counts within edits_since_pass, whatever the state
    return found


def _has_away_edits(db: sqlite3.Connection, project: str) -> bool:
    from tabstop.store.meta import AWAY

    found = db.execute(
        "SELECT 1 FROM work WHERE project = ? AND hidden = ? LIMIT 1", (project, AWAY)
    ).fetchone()
    return bool(found)


def _has_away_runs(db: sqlite3.Connection, project: str) -> bool:
    """Whether runs an older Tabstop filed here wait for a transcript that is gone or off."""
    from tabstop.store.meta import AWAY

    found = db.execute(
        "SELECT 1 FROM test_runs WHERE project = ? AND hidden = ? LIMIT 1", (project, AWAY)
    ).fetchone()
    return bool(found)


def _newest_edit(db: sqlite3.Connection, project: str) -> str | None:
    row = db.execute(
        f"SELECT julianday(at) AS jd FROM work WHERE {CODE} AND julianday(at) IS NOT NULL "
        "ORDER BY julianday(at) DESC LIMIT 1",
        (project,),
    ).fetchone()
    if row is None:
        return None
    return db.execute(
        f"SELECT {ISO} FROM work WHERE {CODE} AND julianday(at) = ? ORDER BY at, rowid LIMIT 1",
        (project, row["jd"]),
    ).fetchone()[0]


def _uncovered(
    db: sqlite3.Connection,
    project: str,
    runs: dict | None,
    window: tuple[int, int] | None = None,
    kind: str = CODE,
) -> tuple[int, dict, bool]:
    """The edits of this kind (code by default) these runs do not cover, their display names with
    the newest time of each (and under None the count of edits with no path), and whether one of
    them arrived inside the window.

    No runs covers nothing. An edit is uncovered when its time does not parse, when it is later
    than the runs, or when it ties with them and ANY run in the set fails to cover it: the run
    must be in the same session and know its position after the edit's. Every comparison is SQL,
    so the progress handler bounds it.
    """
    jd = runs["jd"] if runs else NEVER
    low, high = window or (0, 0)
    names: dict[str | None, float | None] = {}
    count, fresh = 0, False
    queries = [
        ("julianday(at) > ?", (jd,)),
        ("julianday(at) IS NULL", ()),
    ]
    if runs:
        marks = ",".join("?" * len(runs["results"]))
        queries.append(
            (
                "julianday(at) = ? AND EXISTS (SELECT 1 FROM test_runs t WHERE t.project = ? AND "
                f"{visible('t.')} AND t.result IN ({marks}) AND julianday(t.at) = ? "
                "AND NOT (t.session = work.session AND t.call_byte IS NOT NULL AND "
                "t.call_byte > work.byte))",
                (jd, project, *runs["results"], jd),
            )
        )
    for edge, args in queries:
        for row in db.execute(
            "SELECT path, MAX(julianday(at)) AS jd, COUNT(*) AS n, "
            f"COALESCE(SUM(seq > ? AND seq <= ?), 0) AS fresh FROM work WHERE {kind} AND {edge} "
            "GROUP BY path",
            (low, high, project, *args),
        ):
            count += row["n"]
            fresh = fresh or bool(row["fresh"])
            if row["path"]:
                _name(names, row["path"], row["jd"])
            else:
                names[None] = names.get(None, 0) + row["n"]
    return count, names, fresh


def _name(names: dict, path: str, jd: float | None) -> None:
    shown = printable(path)
    names[shown] = max(names.get(shown) or NEVER * 2, jd if jd is not None else NEVER * 2)


def _unnamed(count: int) -> str:
    """ "3 edits whose file names weren't recorded", or the one-edit form."""
    if count == 1:
        return "1 edit whose file name wasn't recorded"
    return f"{count} edits whose file names weren't recorded"


def _changed(found: Proof) -> str:
    """ "3 files changed (a.py, b.py and 1 more)": the named files an unproven project changed,
    then the edits with no stored path, as a count. A missing name is never shown as if it were
    one."""
    total = len(found.touched)
    names = ", ".join(found.touched[:2]) + (f" and {total - 2} more" if total > 2 else "")
    said = f"{total} {'file' if total == 1 else 'files'} changed ({names})"
    return f"{said} and {_unnamed(found.unnamed)}" if found.unnamed else said


def _only_unnamed(found: Proof) -> str:
    """ "19 edits since the last passing run (file names weren't recorded)"."""
    since = "since the last passing run" if found.has_pass else "and no passing run yet"
    edits = "1 edit" if found.unnamed == 1 else f"{found.unnamed} edits"
    names = "its file name wasn't" if found.unnamed == 1 else "file names weren't"
    return f"{edits} {since} ({names} recorded)"


def failing(names: list[str]) -> str:
    if not names:
        return ""
    return f" in {textclean.clean(names[0], 'COMMAND')}" + (
        f" and {len(names) - 1} more" if len(names) > 1 else ""
    )


def sentence(found: Proof) -> str:  # noqa: PLR0911 - each early return names one verdict
    """What the tests say about a project's edits, in the one wording every screen uses.

    Empty when the project has no edits.
    """
    if found.state == "checking":
        return CHECKING
    if found.state == "ok" and found.docs:
        assert found.run_at is not None  # a passed state rests on a run
        return f"passed after the last code edit {at_stamp(found.run_at)}, only docs changed since"
    if found.state == "ok":
        assert found.run_at is not None  # a passed state rests on a run
        return f"passed after the last edit {at_stamp(found.run_at)}"
    if found.state == "failed":
        assert found.run_at is not None  # a failed state rests on a run
        return f"tests failed {at_stamp(found.run_at)}{failing(found.failed)}"
    if found.state == "unrun" and found.upgraded:
        return f"{UPGRADED}, and {_changed(found)}" if found.edits else UPGRADED
    if found.state in ("stale", "unrun") and found.unnamed and not found.touched:
        return _only_unnamed(found)
    if found.state in ("stale", "unrun"):
        return f"tests not run since {_changed(found)}"
    return ""


def needs_you(found: Proof) -> bool:
    return found.state in ("stale", "unrun", "failed")


def card_line(found: Proof) -> str:
    """One line for the assistant when the state is stale or failed; empty otherwise."""
    if found.state == "failed":
        return f"! {sentence(found)}. Run the tests again before saying it is done."
    if found.state != "stale":
        return ""
    return f"! {sentence(found)}. Run the tests before saying it is done."


def as_json(found: Proof) -> dict:
    """The object `check --json` and `status --json --rich` give, as version 1 first defines it in
    0.3.0, the first public release. A key is renamed or removed only with a new version."""
    return {
        "state": found.state,
        "passed_after_edit": found.proven,
        "edits_since_pass": found.edits,
        "files": found.files,
        "more": found.more,
        "edited_at": found.edited_at,
        "run_at": found.run_at,
        "passed_at": found.passed_at,
        "failed": found.failed,
        "covers": "claude-code-edits",
        "docs_edits": found.docs,
        "unnamed_edits": found.unnamed,
    }

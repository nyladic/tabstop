"""The rows a project's block is made of, shared by the overview and status."""

from datetime import datetime, timedelta

from tabstop.core import agentproof, proof, textclean
from tabstop.core.viewtypes import parse_time

from . import text

LISTED = 3  # problems a block lists before "and N more"
ACTIVE_DAYS = 7  # a project quiet for longer raises no "!" and does not count as needing you


def proof_text(found, note: str) -> tuple | None:
    """The tests row for a proof: a "!" when it needs you, else "tests", with the subagent note."""
    alone = "only docs edited" if found.only_docs else "no edits of its own recorded"
    line = proof.sentence(found) or (alone if note else "")
    if not line:
        return None
    return ("!" if proof.needs_you(found) else "tests", line + note)


CHECKING = proof.CHECKING


def checking(db, project: str) -> bool:  # noqa: ARG001 -- every project waits alike
    """Whether any older run still waits for its check (see proof.waiting)."""
    return proof.waiting(db)


def has_tests_or_edits(db, project: str) -> bool:
    """Whether a project has any edit or test run stored, shown or not, so a tests line is due."""
    return any(
        db.execute(f"SELECT 1 FROM {table} WHERE project = ? LIMIT 1", (project,)).fetchone()
        for table in ("work", "test_runs")
    )


def proof_item(db, project: str) -> tuple | None:
    """The tests row of a project that has edits."""
    if checking(db, project) and has_tests_or_edits(db, project):
        return ("tests", CHECKING)
    found = proof.read(db, project)
    return proof_text(found, agentproof.disclose(db, project, found))


def is_active(last: str, now: datetime) -> bool:
    """Whether a project's newest authorized activity is less than ACTIVE_DAYS * 24 hours old.

    An unreadable or missing time is not active; a time in the future is.
    """
    at = parse_time(last) if last else None
    return at is not None and now - at < timedelta(days=ACTIVE_DAYS)


def last_active(db, project: str) -> str:
    """When anything last happened in a project, or an empty string."""
    from .notes import last_active as newest

    return newest(db, project)


def needs_you(db, project: str, now: datetime, found=None) -> bool:
    """The one rule every screen uses for "needs you": tests that need a run in a project active in
    the last ACTIVE_DAYS days, which is something Tabstop can prove. A quiet project's old warning
    waits in status and check."""
    if checking(db, project):
        return False  # its tests line waits for the check, so it asks nothing of you yet
    found = found if found is not None else proof.read(db, project)
    return proof.needs_you(found) and is_active(last_active(db, project), now)


KINDS = {
    "not-at-end": "a note was not at the end of a reply",
    "bad-line": "a note line was not in the right format",
}


def problem_text(finding) -> str:
    """One problem as a sentence: what happened, its day, then the line it is about.

    A line cut when it was stored already ends with "…" (core.notes.cut), so nothing is guessed.
    """
    detail = textclean.clean(finding.detail, "DETAIL")
    reason = KINDS.get(finding.kind)
    if not reason:
        return detail
    day = text.short_day(finding.at, datetime.now().astimezone().date()) if finding.at else ""
    return f"{reason}{f' on {day}' if day else ''} ({detail})"


def problem_items(
    details: list[str],
    name: str,
    listed: int | None = LISTED,
    hint=lambda text: text,
    point: bool = True,
) -> list[tuple]:
    """Problem rows: a plain label (a malformed note is not a "!"), each ending with the way on,
    unless the reader is already on the page the way leads to."""
    way = f" (see {hint(f'tabstop status {name}')})" if point else ""
    items = [("problem", f"{detail}{way}") for detail in details[:listed]]
    if listed is not None and len(details) > listed:
        items.append(("", f"and {len(details) - listed} more in tabstop status {name}"))
    return items


def verdict(found) -> tuple[str, str]:
    """What the tests say as one sentence, then what to do about it, for "Needs you". The words that
    are the trouble come first in the sentence, so a terminal can paint them red. Empty when the
    tests ask nothing of you."""
    line = proof.sentence(found)
    if not proof.needs_you(found) or not line:
        return "", ""
    first = line[0].upper() + line[1:]
    red = next((p for p in RED_WORDS if first.startswith(p)), "")
    again = "Run them again." if found.state == "failed" else "Run the tests."
    return red, f"{prose_end(first)} {again}"


RED_WORDS = ("Tests failed", "Tests not run", "No test runs recorded")


def prose_end(text: str) -> str:
    from .prose import with_stop

    return with_stop(text)

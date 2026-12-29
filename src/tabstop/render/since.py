"""Say what happened after a note, in the one wording every screen uses."""

import sqlite3
from collections.abc import Callable

from tabstop.core.viewtypes import Status, View
from tabstop.render import phrase
from tabstop.store.refs import allowed_loaded

from .git import repo_since
from .text import counted

IN_SCOPE = " AND cwd IN (SELECT cwd FROM allowed_folders)"


def since_note(
    messages: int = 0,
    commits: int = 0,
    turns: int = 0,
    codex: str = "",
    files: int = 0,
    unknown: str = "",
    anchor: str = "this note",
) -> str:
    """Say what happened after a note: "2 commits since this note", zero counts left out.

    `anchor` names the note the counts start from. Uncommitted files are a count of now, not of
    changes after the note, so they are said on their own. Unnoted turns count against shown
    stopped notes, so with none shown (anchor "the newest note") they are said on their own too.
    """
    timed = []
    if messages:
        timed.append(counted(messages, "message") + " from you" + codex)
    if commits:
        timed.append(counted(commits, "commit"))
    turned = f"{counted(turns, 'turn')} used file tools with no note" if turns else ""
    if turned and anchor != "the newest note":
        timed.append(turned)
        turned = ""
    now = [part for part in (counted(files, "uncommitted file") if files else "", turned) if part]
    text = ", ".join(timed) + f" since {anchor}" if timed else ""
    if not text and not now:
        text = f"nothing new since {anchor}"
    text = ", ".join(part for part in (text, *now) if part)
    return phrase.with_aside(text, unknown)


def after_sentence(
    messages: int = 0,
    commits: int = 0,
    turns: int = 0,
    codex: str = "",
    anchor: str = "this note",
) -> str:
    """What came after a note as plain sentences, such as "1 message from you and 2 commits came
    after this note." A count of nothing is left out, and so is a sentence with nothing to say."""
    came = [counted(messages, "message") + " from you" + codex] if messages else []
    came += [counted(commits, "commit")] if commits else []
    parts = [f"{phrase.listing(came)} came after {anchor}."] if came else []
    if turns:
        parts.append(f"{counted(turns, 'turn')} used file tools with no note.")
    return " ".join(parts)


def cutoff(notes: list[Status], shown: list[Status]) -> tuple[str, str] | None:
    """The moment every count starts from and how the line names it. That is the newest stopped
    note shown, which the line sits under, else the newest standing note of any type. A forgotten
    or replaced note never sets it."""
    if shown:
        return max(note.at for note in shown), "this note" if len(shown) == 1 else (
            "the newest of these notes"
        )
    kept = [note.at for note in notes if note.status == "standing"]
    return (max(kept), "the newest note") if kept else None


def typed_since(db: sqlite3.Connection, project: str, since: str) -> int:
    """Count the messages the person typed in a project after a moment."""
    return db.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT ref FROM events "
        "WHERE project = ? AND who = 'you' AND how != 'script' AND at > ?"
        + (IN_SCOPE if allowed_loaded(db) else "")
        + ")",
        (project, since),
    ).fetchone()[0]


def from_codex(db: sqlite3.Connection, project: str, since: str = "") -> str:
    """Say ' (N from Codex)' for the typed messages stored from Codex sessions, or nothing."""
    found = db.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT ref FROM events "
        "WHERE project = ? AND who = 'you' AND how != 'script' AND at > ? "
        "AND session LIKE 'codex:%'" + (IN_SCOPE if allowed_loaded(db) else "") + ")",
        (project, since),
    ).fetchone()[0]
    return " " + phrase.aside(f"{found} from Codex") if found else ""


def unnoted(seen: View, project: str, work: str) -> int:
    """File-tool turns with no note after `work`, the newest stopped note shown, or ever."""
    return sum(owner == project and last > work for _, _, owner, last in seen.unnoted)


def activity_line(
    db: sqlite3.Connection,
    seen: View,
    project: str,
    notes: list[Status],
    shown: list[Status],
    count: Callable[[str], tuple[int, int, str]] | None = None,
) -> str:
    """Say how much happened after the note the line counts from, because an old note may no
    longer be true. `shown` is the stopped notes shown with it. `count`
    reads git since a moment, else the project's stored folder is read."""
    found = cutoff(notes, shown)
    if found is None:
        return ""
    since, anchor = found
    commits, files, unknown = (
        count(since) if count else repo_since(seen.roots.get(project, ""), since)
    )
    return since_note(
        typed_since(db, project, since),
        commits,
        unnoted(seen, project, since if shown else ""),
        from_codex(db, project, since),
        files,
        unknown,
        anchor=anchor,
    )

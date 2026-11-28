"""The user's own words, read from the folders the scope and the ignored list admit."""

import re
import sqlite3

from tabstop.core.projects import event_in_scope, is_ignored, snapshot_facts
from tabstop.core.textclean import clean
from tabstop.store.refs import allowed_loaded
from tabstop.store.scope import ignored_paths, scope_folders

from .text import without_pastes

SCAN_MESSAGES = 200  # the card looks at this many of the newest authorized messages
MIN_WORDS = 3  # a quoted message with fewer words (placeholders removed) is not worth the room
FEW_TYPED = 3  # a project with fewer typed messages than this also shows what scripts sent
PLACEHOLDER = re.compile(r"\[(?:pasted text|Pasted text #\d+ \+\d+ lines?|Image #\d+)\]")
WORD = re.compile(r"[^\W_]+")


def authorized_window(
    db: sqlite3.Connection, project: str, scanned: int, typed_enough: int | None = None
) -> list[sqlite3.Row]:
    """Give a project's newest authorized messages, typed and script together, newest first.

    Authorization is by the folder each ran in (the same rule as search and the report) and the
    ignored list, before anything is split or filtered. One row per message.
    """
    ignored = ignored_paths(db)
    # A read surface has loaded the snapshot's allowed_folders; a bare connection (a unit
    # fixture) is judged per folder below.
    joined = allowed_loaded(db)
    scope = [] if joined else scope_folders(db)
    allowed: dict[str, bool] = {}
    rows = db.execute(
        "SELECT ref, text, how, cwd FROM events WHERE project = ? AND who = 'you' AND text != '' "
        + ("AND cwd IN (SELECT cwd FROM allowed_folders) " if joined else "")
        + "ORDER BY at DESC, byte DESC",
        (project,),
    )
    found, refs, typed = [], set(), 0
    for row in rows:
        cwd = row["cwd"] if "cwd" in row.keys() else ""  # noqa: SIM118 (Row `in` tests values)
        if cwd not in allowed:
            allowed[cwd] = (
                joined or event_in_scope(cwd, scope, snapshot_facts(db), db=db)
            ) and not is_ignored(cwd, ignored)
        if allowed[cwd] and row["ref"] not in refs:
            refs.add(row["ref"])
            found.append(row)
            typed += row["how"] != "script"
            if len(found) >= scanned or (typed_enough is not None and typed >= typed_enough):
                break
    return found


def _quote(row: sqlite3.Row) -> str:
    """A message quoted whole on one line, with its ID after it so tabstop show opens it."""
    from tabstop.render import phrase
    from tabstop.store.refs import short_ref

    text = clean(row["text"], "EXCERPT")  # the first real sentence, as every excerpt shows it
    return phrase.with_aside(text, short_ref(row["ref"]))


def recent_messages(db: sqlite3.Connection, project: str, most: int) -> list[str]:
    """Give the user's latest typed words, oldest first, whatever notes came after.

    A change of mind may have no note.
    """
    window = authorized_window(db, project, 10**9, typed_enough=most)
    typed = [row for row in window if row["how"] != "script"][:most]
    return [_quote(row) for row in typed][::-1]


def worth_sending(text: str) -> bool:
    """Say whether a message earns room on the card: three words once placeholders go."""
    return len(WORD.findall(PLACEHOLDER.sub(" ", without_pastes(text)))) >= MIN_WORDS


def card_messages(db: sqlite3.Connection, project: str, most: int) -> tuple[list[str], list[str]]:
    """Give the messages the card may quote, newest first: typed ones, then scripts' if few.

    Both come from the newest SCAN_MESSAGES authorized messages, before trivial ones are left out.
    """
    window = authorized_window(db, project, SCAN_MESSAGES)

    def pick(rows, count):
        return [_quote(r) for r in rows if worth_sending(r["text"])][:count]

    typed = pick([r for r in window if r["how"] != "script"], most)
    sent = (
        pick([r for r in window if r["how"] == "script"], most - len(typed))
        if len(typed) < FEW_TYPED
        else []
    )
    return typed, sent



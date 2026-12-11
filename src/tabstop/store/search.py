"""Search notes and messages the user may see."""

import re
import sqlite3
from functools import lru_cache
from typing import cast

from .forgotten_lines import without_forgotten
from .refs import authorize_events, script_sessions
from .scope import project_hidden


def search_terms(words: str) -> list[str]:
    """The words a search looks for, as the index sees them."""
    return re.findall(r"\w+", words)


# a message said in the project, or one whose note is filed under it
IN_PROJECT = (
    " AND (e.project = ? OR EXISTS (SELECT 1 FROM note_projects p WHERE p.session = e.session "
    "AND p.event_ref = e.ref AND p.project = ?))"
)


def search(
    db: sqlite3.Connection,
    words: str,
    project: str | None = None,
    scripts: bool = False,
    shown: set[str] | None = None,
) -> list[sqlite3.Row]:
    """Find messages that hold every word, newest first, each one once even when a forked session
    holds a copy. A project narrows it; messages of script sessions stay out unless asked for.
    """
    terms = search_terms(words)
    if not terms:
        return []
    query = " ".join(f'"{term}"' for term in terms)
    everything = authorize_events(db)
    skip = set() if scripts else script_sessions(db, fresh=False)
    rows = db.execute(
        "SELECT e.ref, e.session, e.project, e.cwd, e.at, e.who, e.how, e.text, e.turn "
        "FROM events_search s JOIN events e ON e.id = s.rowid WHERE events_search MATCH ? AND "
        "e.hidden = 0 "
        "AND e.cwd IN (SELECT cwd FROM allowed_folders)"
        + (IN_PROJECT if project else "")
        + " ORDER BY e.at DESC, e.ref, e.session",
        (query, project, project) if project else (query,),
    ).fetchall()
    found, seen = [], set()
    for row in rows:
        if (
            row["session"] in skip
            or row["ref"] in seen
            or project_hidden(row["project"], shown, everything)
        ):
            continue
        seen.add(row["ref"])
        found.append(row)
    return left_whole(db, found, terms)


def left_whole(db: sqlite3.Connection, rows: list, terms: list[str]) -> list:
    """The rows without their forgotten note lines. A message that held a word only in such a line
    is not a match, so it goes."""
    kept = []
    for row in without_forgotten(db, rows):
        if row["cut"]:
            tokens = note_tokens(row["text"])
            if not all(term_hit(tokens, term, prefix=False) for term in terms):
                continue
        kept.append(row)
    return kept


STOP_WORDS = frozenset(
    (
        "a an and any are as at be been but by can could did do does for from had has have here "
        "how i if in into is it its may me might my of on or "
        "our shall should so some than that the their then there these this those to us was we "
        "were what when where which who whom why will with "
        "would you your about also just please"
    ).split()
)


# a word this long or longer also matches the words that begin with it, in the word-match fallback
# and in notes
PREFIX_FROM = 4


def query_plan(words: str) -> tuple[list[str], list[str], list[str]]:
    """Split a question into what is searched for: the words as typed without the fixed stop words
    (all of them stay, there is no cap), the lowercased words, and the stop words dropped. A
    question made only of stop words is searched as typed."""
    terms = search_terms(words)
    kept = [term for term in terms if term.lower() not in STOP_WORDS]
    if not kept:
        return terms, [term.lower() for term in terms], []
    return (
        kept,
        [term.lower() for term in kept],
        [term.lower() for term in terms if term.lower() in STOP_WORDS],
    )


SCRATCH = "scratch"  # tables of a private in-memory index, not of the store


def note_tokens(text: str) -> list[str]:
    """The words of a text exactly as the search index makes them, in order: the text goes through
    an in-memory FTS5 table with the same tokenizer as the real index (unicode61) and its words are
    read back from fts5vocab. Nothing about the tokenizer is restated here.
    """
    return list(index_words(text))


@lru_cache(maxsize=1)
def scratch_index() -> sqlite3.Connection:
    """The private in-memory index, made on first use."""
    index = sqlite3.connect(":memory:")
    index.execute(f"CREATE VIRTUAL TABLE {SCRATCH} USING fts5(x)")
    index.execute(f"CREATE VIRTUAL TABLE {SCRATCH}_words USING fts5vocab({SCRATCH}, 'instance')")
    return index


@lru_cache(maxsize=4096)
def index_words(text: str) -> tuple:
    index = scratch_index()
    index.execute(f"DELETE FROM {SCRATCH}")
    index.execute(f"INSERT INTO {SCRATCH} (x) VALUES (?)", (text,))
    return tuple(
        row[0] for row in index.execute(f"SELECT term FROM {SCRATCH}_words ORDER BY offset")
    )


def prefix_term(term: str) -> bool:
    """Whether a typed word also matches longer words that begin with it."""
    return len(term) >= PREFIX_FROM


def term_label(term: str) -> str:
    """A word as the fallback labels it: with a star when it matches by prefix."""
    return term.lower() + ("*" if prefix_term(term) else "")


def term_hit(tokens: list[str], term: str, prefix: bool = True) -> bool:
    """Whether a text's words hold a typed word: a word of the index equal to it, or beginning with
    it when it is long enough. A typed word the index splits (foo_bar) needs its parts next to each
    other, as the phrase the index searches for.
    """
    parts = note_tokens(term)
    if not parts:
        return False
    last = len(parts) - 1
    for start in range(len(tokens) - last):
        if tokens[start : start + last] == parts[:last] and (
            tokens[start + last] == parts[last]
            or (prefix and prefix_term(term) and tokens[start + last].startswith(parts[last]))
        ):
            return True
    return False


def search_partial(
    db: sqlite3.Connection,
    terms: list[str],
    project: str | None = None,
    scripts: bool = False,
    shown: set[str] | None = None,
) -> list[tuple[sqlite3.Row, list[str]]]:
    """The word-match fallback: messages that hold some of the words, each with the words it held.
    Used only when no message holds them all. Every distinct word is matched literally, and by
    prefix when it is long enough. Only allowed, unhidden messages take part. Best first by keys
    that do not depend on any other document: the most words, then newest, then ID, then session. A
    message appears once (the first copy by that order), and the same filters as `search` apply."""
    distinct = list(dict.fromkeys(term.lower() for term in terms))
    if not distinct:
        return []
    query = " OR ".join(f'"{term}"' + ("*" if prefix_term(term) else "") for term in distinct)
    everything = authorize_events(db)
    skip = set() if scripts else script_sessions(db, fresh=False)
    rows = db.execute(
        "SELECT e.ref, e.session, e.project, e.cwd, e.at, e.who, e.how, e.text, e.turn "
        "FROM events_search s JOIN events e ON e.id = s.rowid WHERE events_search MATCH ? AND "
        "e.hidden = 0 "
        "AND e.cwd IN (SELECT cwd FROM allowed_folders)" + (IN_PROJECT if project else ""),
        (query, project, project) if project else (query,),
    ).fetchall()
    found = []
    for row in without_forgotten(db, rows):
        if row["session"] in skip or project_hidden(row["project"], shown, everything):
            continue
        tokens = note_tokens(row["text"])
        held = [term for term in distinct if term_hit(tokens, term)]
        if held:
            found.append((row, held))
    found.sort(key=lambda item: item[0]["session"])
    found.sort(key=lambda item: item[0]["ref"])
    found.sort(key=lambda item: item[0]["at"], reverse=True)
    found.sort(key=lambda item: -len(item[1]))
    seen, unique = set(), []
    for row, held in found:
        if row["ref"] not in seen:
            seen.add(row["ref"])
            unique.append((row, held))
    return cast("list[tuple[sqlite3.Row, list[str]]]", unique)

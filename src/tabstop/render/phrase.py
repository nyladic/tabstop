"""The one place composed fragments get their punctuation.

Screens build lines from parts. These helpers own the brackets, joins, plurals and the words for
internal kinds, so two asides never become two brackets in a row, a count never reads "1 notes",
"and 0 more" never shows, and a slug such as wrong-type never reaches a screen.
"""

import shlex

# The test harness sets this by import (tests/clock.py), never by a setting a user has. Then an
# unknown slug raises, so a new kind breaks the suite and not the screen.
STRICT = False
FALLBACK = "other"
ELLIPSIS = "…"

# Internal kinds and the words a person reads for them.
WORDS = {
    # note types
    "state": "now",
    "decided": "decided",
    "rule": "rule",
    # problem kinds
    "unknown-target": "names an ID Tabstop does not know",
    "wrong-type": "tried to replace a note of another type",
    "wrong-project": "tried to replace a note in another project",
    "colliding-ref": "shares its ID with another note",
    "colliding-project": "names a project two folders share",
    "conflict": "conflicts with another note",
    "not-at-end": "was not at the end of a reply",
    "bad-line": "was not in the right format",
    "tag-unknown": "names a project Tabstop does not know",
    "tag-ambiguous": "names a project two folders share",
    "tag-malformed": "has project names Tabstop could not read",
    "no-project": "is about no project Tabstop knows",
    "changed-text": "was rewritten in its transcript",
    "session-mismatch": "came from another session",
    "rewritten": "was rewritten under the reader",
    # actions and states
    "forget": "forgotten",
    "unforget": "brought back",
    "erase": "erased",
    "standing": "still current",
    "replaced": "replaced",
}
# Display placeholders for a missing value. JSON writes null instead of any of these.
PLACEHOLDERS = frozenset({"", "-", "--:--", "?", "unknown", "none", ELLIPSIS})


class UnknownSlug(KeyError):
    """An internal kind with no words, raised only when STRICT."""


def word(slug: str) -> str:
    """The words for an internal kind, or "other" for one this version does not know."""
    found = WORDS.get(slug)
    if found is not None:
        return found
    if STRICT:
        raise UnknownSlug(slug)
    return FALLBACK


def aside(*parts: str) -> str:
    """The non-empty parts in one pair of brackets, or nothing."""
    kept = [part.strip() for part in parts if part and part.strip()]
    kept = [part[1:-1] if part.startswith("(") and part.endswith(")") else part for part in kept]
    return f"({', '.join(kept)})" if kept else ""


def with_aside(text: str, *parts: str) -> str:
    """The text with its asides in one pair of brackets after it, or the text alone."""
    found = aside(*parts)
    return f"{text} {found}" if text and found else (text or found)


def listing(items) -> str:
    """Items joined as a sentence lists them: a, b and c."""
    kept = [str(item) for item in items if str(item)]
    if len(kept) <= 1:
        return "".join(kept)
    return ", ".join(kept[:-1]) + " and " + kept[-1]


def count(number: int, noun: str, plural: str = "") -> str:
    """A count with its noun in the right form."""
    return f"{number} {noun}" if number == 1 else f"{number} {plural or noun + 's'}"


def more(number: int, where: str = "") -> str:
    """`and 3 more`, with where to see them, or nothing for none."""
    if number <= 0:
        return ""
    return f"and {number} more" + (f" in {where}" if where else "")


def sentence(text: str) -> str:
    """Text as one sentence, with a capital first letter and one full stop."""
    text = text.strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "?", "!", ELLIPSIS)) else text + "."


def command(*argv: str) -> str:
    """A command offered for copying, quoted for POSIX shells."""
    return shlex.join(argv)

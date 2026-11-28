"""The rules every string of JSON contract 2 passes through: credentials, paths, size, times."""

import re
import sqlite3
from datetime import datetime, timedelta, timezone

from tabstop.core import textclean
from tabstop.core.secrets import CREDENTIAL, has_secret
from tabstop.core.viewtypes import parse_time

REDACTED = "[redacted]"
PATH_MARK = "[path]"
ID = re.compile(r"[a-z0-9]{6,64}")
# A path starts at a slash, a ~/ or ~name/, a drive letter or \\ that does not follow a name
# character, and ends at the first whitespace, so the words after it stay as they were typed.
# Quotes, brackets and punctuation at its end stay outside the marker.
PATH = re.compile(
    r"(?<![\w.-])(?:[A-Za-z]:[\\/](?:Documents and Settings(?=[\\/]))?|\\\\|~[\w.-]*\$?/"
    r"|/(?=\S))\S*"
)
# A path that ends inside a Windows user's folder. A Windows user name may hold spaces, so
# everything after it to the next separator is the name, or to the end of the line when none
# follows. A Linux or macOS user name holds no space, so its path ends at the first whitespace.
WINDOWS_HOME = re.compile(
    r"[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/][^\\/]*", re.IGNORECASE
)
SEPARATOR = re.compile(r"[\\/]|\n")


class Unusable(Exception):
    """A structural field of an entry (an id, a time) that the contract cannot carry."""


def cut(text: str, limit: int) -> str:
    """The text as it is when it fits `limit` bytes, else cut on a character and ended with dots."""
    if len(text.encode()) <= limit:
        return text
    return text.encode()[: limit - 3].decode(errors="ignore").rstrip() + "..."


def plain(text: str, multiline: bool = False) -> str:
    """Terminal-safe, as every screen has it (see textclean.safe). One line with single spaces,
    or lines kept when `multiline`."""
    if multiline:
        text = textclean.safe(text, lines=True)
        return "\n".join(line.rstrip() for line in text.split("\n")).strip("\n")
    return " ".join(textclean.safe(text).split())


def redact(text: str) -> str:
    """The whole string becomes the marker when it holds a credential."""
    # a value a screen helper already masked in part is hidden whole, as the contract says
    return REDACTED if has_secret(text) or REDACTED in text else text


def rest_of_windows_name(text: str, at: int) -> int:
    """Where a Windows home path that ends at `at` really ends, its name hidden whole.

    That is past the next folder separator and the rest of the path after it, with its closing
    punctuation left out, or the end of the line when no separator follows.
    """
    found = SEPARATOR.search(text, at)
    if not found or found.group() == "\n":
        return found.start() if found else len(text)
    ahead = re.match(r"\S*", text[found.end() :])
    assert ahead is not None  # `\S*` matches even the empty string
    tail = ahead.group().rstrip("\"'`)]}>,;:.!?")
    return found.end() + len(tail)


def without_paths(text: str) -> str:
    """Each absolute path becomes the marker, and no home folder or user name is left."""
    parts, at = [], 0
    for found in PATH.finditer(text):
        if found.start() < at:
            continue
        path = found.group().rstrip("\"'`)]}>,;:.!?")
        end = found.start() + len(path)
        if WINDOWS_HOME.fullmatch(path):
            end = rest_of_windows_name(text, found.end())
        parts += [text[at : found.start()], PATH_MARK]
        at = end
    return "".join(parts) + text[at:]


def words(text: str, limit: int, paths: bool = True) -> str | None:
    """A free-text field: cleaned, redacted, path-free, cut. None when nothing is left."""
    text = redact(plain(text))
    text = without_paths(text) if paths and text != REDACTED else text
    return cut(text, limit) if text else None


def message(text: str, limit: int) -> tuple[str | None, bool]:
    """A message's text, keeping its lines and its paths, but with each home folder written as ~;
    says whether it was cut."""
    text = redact(plain(textclean.home(text), multiline=True))
    return (cut(text, limit) if text else None), len(text.encode()) > limit


def note_text(text: str, limit: int) -> tuple[str | None, bool]:
    """A note's own text in `show`, keeping its lines, without paths; says whether it was cut."""
    text = redact(plain(text, multiline=True))
    text = without_paths(text) if text != REDACTED else text
    return (cut(text, limit) if text else None), len(text.encode()) > limit


def name_char(char: str) -> bool:
    """A character a reader program accepts around a slash: ASCII letters, digits, and - _ ."""
    return bool(char) and ((char.isascii() and char.isalnum()) or char in "-_.")


def error_text(text: str) -> str:
    """An error message: one line, redacted, no path, 300 bytes at most."""
    text = redact(plain(text)) or "no detail"
    text = without_paths(text) if text != REDACTED else text
    kept = []
    for at, char in enumerate(text):
        near = (text[at - 1] if at else "", text[at + 1 : at + 2])
        stray = char in "\\~" or (char == "/" and not all(map(name_char, near)))
        kept.append(" " if stray else char)
    return cut(" ".join("".join(kept).split()) or "no detail", 300)


ZERO = "0001-01-01T00:00:00Z"  # the program reads this time as no time at all, and refuses it


def when(at: str) -> str:
    """A stored time as RFC 3339 in UTC with a time of day, or Unusable."""
    moment = parse_time(at or "")
    if moment is None or ("T" not in at and " " not in at):
        raise Unusable("time")
    try:
        printed = moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()[:-6] + "Z"
    except OverflowError as error:  # a year 1 time east of UTC has no UTC form
        raise Unusable("time") from error
    if printed == ZERO:
        raise Unusable("time")
    return printed


def from_key(key: int) -> str:
    """A stored time key, UTC microseconds since 1970, as `when` prints a time."""
    try:
        moment = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=key)
    except OverflowError as error:
        raise Unusable("time") from error
    return when(moment.isoformat())


def printed(ref: str) -> str:
    """A stored id as the contract prints it: lowercase letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", ref.lower())


class Printed:
    """Which printed ids more than one stored id shares, counted once per call."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.counts: dict[str, int] | None = None

    def stored(self) -> list[str]:
        return [
            row[0]
            for row in self.db.execute(
                "SELECT ref FROM event_rows UNION SELECT ref FROM note_rows "
                "WHERE type NOT IN ('open', 'done')"
            )
        ]

    def count(self, ref: str) -> int:
        if self.counts is None:
            self.counts = {}
            for one in self.stored():
                key = printed(one)
                self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts.get(printed(ref), 0)

    def usable(self, ref: str) -> str:
        """The id to print for a stored id, or Unusable when it breaks the pattern or is shared."""
        found = printed(ref)
        if not ID.fullmatch(found) or CREDENTIAL.search(found) or self.count(ref) > 1:
            raise Unusable("id")
        return found

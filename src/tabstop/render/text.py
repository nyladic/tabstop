"""Width-aware text helpers shared by every screen."""

import os
import re
import unicodedata
from pathlib import Path

from tabstop.core.textclean import PASTE, clean, safe
from tabstop.core.viewtypes import parse_time

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
SGR = re.compile(r"(\x1b\[[0-9;]*m)")
LINT_MARKS = "\ufdd0\ufdd1"  # the output lint marks around user text take no column
INIT_MARK = (
    "(from init) "  # an older version's history import wrote it before a note's text as provenance
)
INIT_SESSION = (
    "init-"  # a history import of an older version is read from a file named init-<project>
)


def plain(_kind: str, text: str) -> str:
    """Leave text uncoloured, which every view does unless the terminal asks otherwise."""
    return text


def counted(number: int, word: str, plural: str = "") -> str:
    """Say a count with its word in the right form."""
    return f"{number} {word}" if number == 1 else f"{number} {plural or word + 's'}"


def whole(text: str) -> str:
    """Fold whitespace onto one line. Nothing is ever cut: screens wrap under their column."""
    return " ".join(text.split())


ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "vs.", "cf.", "mr.", "dr.", "no.")
SENTENCE_END = re.compile(r"[.?!]+(?= +[A-Z0-9])")


def sentence_end(line: str, start: int = 0) -> int:
    """Where the sentence of a line that begins at `start` ends (an index just past it)."""
    for found in SENTENCE_END.finditer(line, start):
        word = line[start : found.end()].rsplit(" ", 1)[-1].lower()
        if word not in ABBREVIATIONS:
            return found.end()
    return len(line)


def first_line(text: str) -> str:
    """The first non-empty line, folded, skipping lines that hold only a code fence."""
    return next(
        (
            " ".join(row.split())
            for row in text.splitlines()
            if row.strip() and row.strip()[:3] != "```"
        ),
        "",
    )


def first_sentence(text: str) -> str:
    """The first sentence of the first non-empty line, whole.

    A sentence ends at ".", "?" or "!" followed by spaces and then an uppercase letter or a digit,
    or at the end of the line. It does not end after an abbreviation, and a full stop inside a token
    (a path, a version, a URL) has no space after it, so it never ends one.
    """
    line = first_line(text)
    return line[: sentence_end(line)]


LIST_MARK = re.compile(r"^(?:#+|\d+[.)]|[-*•])\s+")  # a heading, list number or bullet before text
REAL_WORDS = 3  # a shorter line ("1.", "Noted.", "Done") says too little to stand for a reply


def first_real_sentence(text: str) -> str:
    """The first sentence of a reply that says something: a line's list number, bullet or heading
    mark is dropped, and a sentence of fewer than 3 words is passed over. A reply with none gives
    its plain first sentence."""
    for row in text.splitlines():
        line = " ".join(row.split())
        if not line or line[:3] == "```":
            continue
        line = LIST_MARK.sub("", line)
        begin = 0
        while begin < len(line):  # a short opener such as "Done." gives way to the next sentence
            end = sentence_end(line, begin)
            sentence = line[begin:end].strip()
            if len(sentence.split()) >= REAL_WORDS:
                return sentence
            begin = end
    return first_sentence(text)


CODE_SPAN = re.compile(r"(`+)(?=[^`])(.+?)(?<=[^`])\1")
BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
ITALIC = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])")
# _words_ and __a few words__ around words, never the underscores of a name such as test_x, a
# file such as _config_.py, or __init__. One word between double underscores stays as written,
# since a Python name such as __init__ or __main__ looks the same and must not change.
UNDER = re.compile(r"(?<![\w_./])_(?=[^\s_])([^_\n]+?)(?<=[^\s_])_(?![\w_]|\.\w)")
DOUBLE_UNDER = re.compile(r"(?<![\w_./])__(?=[^\s_])([^_\n]* [^_\n]*?)(?<=[^\s_])__(?![\w_]|\.\w)")
LINK = re.compile(r"!?\[([^\]\n]+)\]\((?:[^()\s]|\([^()\s]*\))+\)")  # one level of ( ) inside
LINE_MARK = re.compile(r"^[ \t]*(?:#{1,6}|>|[-*+•]|\d{1,3}[.)])[ \t]+", re.M)


def plain_markdown(text: str) -> str:
    """A message as plain words: bold and italic stars, inline code ticks, a link's brackets and
    address, and each line's list number, bullet, quote or heading mark go, and what they held
    stays. Underscores around words go too, but not those inside names such as __init__ and
    test_x."""
    # Code spans are held as \x01 number \x02. Those two controls are taken out of the text
    # first, as terminal safety would, so no literal text can pass for a held span.
    text = LINE_MARK.sub("", text.replace("\x01", "").replace("\x02", ""))
    codes: list[str] = []

    def hold(found: re.Match) -> str:  # a code span keeps its stars, and stars around it still go
        codes.append(found.group(2).strip())
        return f"\x01{len(codes) - 1}\x02"

    text = BOLD.sub(r"\1", LINK.sub(r"\1", CODE_SPAN.sub(hold, text)))
    text = UNDER.sub(r"\1", DOUBLE_UNDER.sub(r"\1", ITALIC.sub(r"\1", text)))

    return re.sub("\x01(\\d+)\x02", lambda found: codes[int(found.group(1))], text)


def note_text(text: str, session: str = "") -> str:
    """A note as a screen or JSON shows it, by the NOTE profile (see textclean). `session` names
    the session the note came from, which is how an import is known."""
    return clean(text, "NOTE", init=session.startswith(INIT_SESSION))


def said(text: str, session: str = "") -> str:
    """A note as a screen shows it, on one line."""
    return note_text(text, session)


def from_init(text: str, session: str = "") -> bool:
    """Whether a note came from an init import, which its session names, and still carries the
    marker as the first words of its text. A person who typed the marker keeps it."""
    return session.startswith(INIT_SESSION) and text.startswith(INIT_MARK)


def shown(text: str, session: str = "") -> str:
    """Return text as a person reads it, without init's provenance marker, which goes only as
    the exact prefix of a note from an init import."""
    return text[len(INIT_MARK) :] if from_init(text, session) else text


def printable(text: str) -> str:
    """Make stored text or a typed argument safe for a terminal, with known secret values
    masked, as the cleaner's LABEL profile does."""
    from tabstop.core import secrets

    return secrets.mask(safe(text))


def printable_lines(text: str) -> str:
    """Apply printable to each line of built output, keeping its line breaks."""
    return "\n".join(printable(line) for line in text.split("\n"))


def without_pastes(text: str) -> str:
    """Show each closed paste as a marker, so the user's own words stay and fit."""
    from tabstop.core.textclean import pastes_marked

    return pastes_marked(text)


def without_paste_tags(text: str) -> str:
    """Drop the tags around a paste and keep its text, so a search hit inside it still shows."""
    return PASTE.sub(lambda found: found.group(1), text)


def local_day(value: str) -> str:
    """Show a timestamp's date as the person's own calendar has it."""
    at = parse_time(value)
    return at.astimezone().date().isoformat() if at else value[:10]


def short_day(value: str, today) -> str:
    """Write a day as "1 Nov", adding the year only when it isn't this year."""
    at = parse_time(value)
    if not at:
        return printable(value[:10])
    day = at.astimezone().date()
    text = f"{day.day} {MONTHS[day.month - 1]}"
    return text if day.year == today.year else f"{text} {day.year}"


def day_word(value: str, today) -> str:
    """Write a day as "today", "yesterday" or "17 Nov" (with the year when it is not this one)."""
    at = parse_time(value)
    gap = (today - at.astimezone().date()).days if at else None
    names: dict[int | None, str] = {0: "today", 1: "yesterday"}
    return names.get(gap) or short_day(value, today)


def state_label(value: str, today) -> str:
    """Label the note on where the work stands "now" when it is from today, else "stopped at"."""
    return "now" if day_word(value, today) == "today" else "stopped at"


def tilde(path: str) -> str:
    """Write a path under the home folder with ~.

    Both the home folder and the path also count under their real path, since projects are
    named by theirs and a home can be reached through a link.
    """
    home = str(Path.home())
    for base in dict.fromkeys((home, os.path.realpath(home))):
        for candidate in dict.fromkeys((path, os.path.realpath(path))):
            if candidate == base or candidate.startswith(base.rstrip("/") + "/"):
                return "~" + candidate[len(base.rstrip("/")) :]
    return path


def home_path(path: str) -> str:
    """A path as a message names it: under the home folder with ~, and a relative one as typed."""
    return tilde(path) if os.path.isabs(path) else path


def cells(text: str) -> int:
    """Count the terminal columns text takes: wide characters take two, combining marks none."""
    return sum(
        0
        if unicodedata.combining(char) or char in LINT_MARKS
        else 2
        if unicodedata.east_asian_width(char) in "WF"
        else 1
        for char in text
    )


def pad(text: str, width: int) -> str:
    """Pad text with spaces to a number of terminal columns."""
    return text + " " * (width - cells(text))


WORD_BREAKS = "./\\_-,:;"  # a word wider than its column may break after one of these
HYPHEN = "-"  # ends a piece cut where the word has no separator
# The narrowest room a wrap uses, so a wide character and its hyphen always fit. A narrower room is
# taken as this wide, since a word split without its mark reads as two words.
MIN_ROOM = 3


def _taken(text: str, room: int) -> int:
    """How many characters of text fit in `room` columns, at least one."""
    used, fits = 0, 0
    for index, char in enumerate(text):
        if index and used + cells(char) > room:
            break
        used, fits = used + cells(char), index + 1
    return fits


ZWJ = "\u200d"


def joined_to_before(word: str, at: int) -> bool:
    """Whether a cut before word[at] would split a supported cluster: a combining mark, a
    variation selector or a skin-tone modifier on what comes before, either side of a zero-width
    joiner, after a virama, or inside a pair of regional indicators."""
    char, before = word[at], word[at - 1]
    if ZWJ in (char, before):
        return True
    if unicodedata.category(char) in ("Mn", "Mc", "Me") or unicodedata.combining(char):
        return True
    if 0xFE00 <= ord(char) <= 0xFE0F or 0x1F3FB <= ord(char) <= 0x1F3FF:
        return True
    if unicodedata.combining(before) == 9:  # a virama joins the next letter
        return True
    if 0x1F1E6 <= ord(char) <= 0x1F1FF:
        run = 0
        while at - run - 1 >= 0 and 0x1F1E6 <= ord(word[at - run - 1]) <= 0x1F1FF:
            run += 1
        return run % 2 == 1
    return False


def at_cluster_edge(word: str, at: int) -> int:
    """The nearest cut at or before `at` that splits no cluster, or the first one after it when
    the word starts with a single cluster wider than the room."""
    cut = at
    while 0 < cut < len(word) and joined_to_before(word, cut):
        cut -= 1
    if cut > 0:
        return cut
    cut = at
    while cut < len(word) and joined_to_before(word, cut):
        cut += 1
    return cut


def cut_point(word: str, room: int) -> tuple[int, str]:
    """Where a word wider than `room` breaks, and the mark that ends its first piece.

    It breaks after the last separator that fits in the second half of the room, so a name such as
    a.b_c keeps its parts whole. A word with none there is cut a column early and the piece ends
    with a hyphen, so a cut never passes for the end of a word.
    """
    room = max(room, MIN_ROOM)
    fits = _taken(word, room)
    used, after = 0, 0
    for index, char in enumerate(word[:fits]):
        used += cells(char)
        if (
            char in WORD_BREAKS
            and 2 * used >= room
            and index + 1 < len(word)
            and not joined_to_before(word, index + 1)
        ):
            after = index + 1
    if after:
        return after, ""
    return at_cluster_edge(word, _taken(word, room - cells(HYPHEN))), HYPHEN


def cleaned_for_wrap(text: str) -> str:
    """The text with home paths written as ~ and token-shaped secrets masked. Every wrapper
    calls it before it cuts a line, because a cut inside a spaced account name leaves a part
    that no later pass can tell is a name. Cleaning twice changes nothing."""
    from tabstop.core import secrets, textclean

    return textclean.home(secrets.mask_shapes(text))


def wrap_cells(text: str, room: int, held: str = "") -> list[str]:
    """Wrap text at spaces to `room` columns, breaking only a word wider than that (see
    cut_point). A word that holds the `held` mark is never broken, so its line may be wider.
    A room under MIN_ROOM columns is taken as MIN_ROOM wide. The text is cleaned first (see
    cleaned_for_wrap)."""
    room = max(room, MIN_ROOM)
    text = cleaned_for_wrap(text)
    lines, line = [], ""
    for token in text.split():
        word = token
        while cells(word) > room and not (held and held in word):
            if line:
                lines.append(line)
                line = ""
            cut, mark = cut_point(word, room)
            lines.append(word[:cut] + mark)
            word = word[cut:]
        if not word:
            continue
        if line and cells(line) + 1 + cells(word) <= room:
            line += " " + word
        elif line:
            lines.append(line)
            line = word
        else:
            line = word
    return [*lines, line] if line else lines or [""]


def _words(line: str) -> list[list[tuple[str, str]]]:
    """Split a line at real spaces into words of (text, colour) pieces."""
    words: list = []
    active = ""
    current: list = []
    for part in SGR.split(line):
        if SGR.fullmatch(part):
            active = "" if part == "\x1b[0m" else part
            continue
        for index, piece in enumerate(re.split(r" +", part)):
            if index and current:
                words.append(current)
                current = []
            if piece:
                current.append((piece, active))
    if current:
        words.append(current)
    return words


def _size(word: list[tuple[str, str]]) -> int:
    return sum(cells(text) for text, _ in word)


def _chop(word: list[tuple[str, str]], room: int) -> tuple[list, list]:
    """Cut a word wider than `room` where cut_point says, keeping each piece's colour."""
    cut, mark = cut_point("".join(text for text, _ in word), room)
    head = []
    while word and cut:
        text, colour = word[0]
        if len(text) > cut:
            head.append((text[:cut], colour))
            word = [(text[cut:], colour), *word[1:]]
            break
        head.append((text, colour))
        cut -= len(text)
        word = word[1:]
    if mark:
        head.append((mark, head[-1][1]))
    return head, word


def _rows(words: list, room: int) -> list[list]:
    room = max(room, MIN_ROOM)
    rows: list = []
    row: list = []
    used = 0
    for piece in words:
        word = piece
        while _size(word) > room:
            if row:
                rows.append(row)
                row, used = [], 0
            head, word = _chop(word, room)
            rows.append([head])
        if not word:
            continue
        size = _size(word)
        if row and used + 1 + size > room:
            rows.append(row)
            row, used = [], 0
        used += size + (1 if row else 0)
        row.append(word)
    if row:
        rows.append(row)
    return rows


def fitted(text: str, width: int | None) -> str:
    """Wrap lines wider than the terminal at spaces, under the same indent and in the same colours.

    Piped output (no width) and lines that already fit are returned untouched.
    """
    if not width:
        return text
    out = []
    for line in cleaned_for_wrap(text).split("\n"):
        if cells(SGR.sub("", line)) <= width:
            out.append(line)
            continue
        indent = len(line) - len(line.lstrip(" "))
        for row in _rows(_words(line), max(width - indent, 1)):
            body = " ".join(
                "".join(f"{colour}{text}\x1b[0m" if colour else text for text, colour in word)
                for word in row
            )
            out.append(" " * indent + body)
    return "\n".join(out)

"""The one cleaner for text Tabstop shows.

Stored text is never changed. Screens, JSON and the card clean it when they print it, with the
profile of the field. `clean(raw, profile)` is a pure function, and `safe` is the terminal safety
every profile starts with.
"""

import functools
import os
import re

from tabstop.core import secrets

LINT_OPEN, LINT_CLOSE = "\ufdd0", "\ufdd1"  # around cleaned user text, only in lint mode
PROFILES = ("NOTE", "EXCERPT", "FULL", "COMMAND", "DETAIL", "POINT", "LABEL", "COMMIT")
REDACTED = secrets.REDACTED
PASTED = "[pasted text]"
INIT_MARK = "(from init)"

# Whole escape sequences: CSI, OSC ended by BEL or ST, the string sequences, and an unfinished
# one up to the end of the text.
ESCAPE = re.compile(
    r"\x1b\[[0-?]*[ -/]*(?:[@-~]|\Z)"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|\Z)"
    r"|\x1b[P^_X][^\x1b]*(?:\x1b\\|\Z)"
    r"|\x1b[ -/]*[0-~]?"
    r"|\x9b[0-?]*[ -/]*(?:[@-~]|\Z)"
    r"|\x9d[^\x07\x9c]*(?:\x07|\x9c|\Z)"
)
# The fixed list of format and direction characters that are removed, as code point ranges. It is
# the Unicode format category as of Unicode 15, and the lint characters. The joiners U+200C and
# U+200D stay, since real scripts and emoji need them.
FORMAT_RANGES = (
    (0xAD, 0xAD), (0x600, 0x605), (0x61C, 0x61C), (0x6DD, 0x6DD), (0x70F, 0x70F),
    (0x890, 0x891), (0x8E2, 0x8E2), (0x180E, 0x180E), (0x200B, 0x200B), (0x200E, 0x200F),
    (0x202A, 0x202E), (0x2060, 0x2064), (0x2066, 0x206F), (0xFEFF, 0xFEFF), (0xFDD0, 0xFDD1),
    (0xFFF9, 0xFFFB), (0x110BD, 0x110BD), (0x110CD, 0x110CD), (0x13430, 0x1343F),
    (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0001, 0xE0001), (0xE0020, 0xE007F),
)  # fmt: skip
SPACES = "\t\n\v\f\r\x1c\x1d\x1e\x1f\x85\u2028\u2029"
_TABLE: dict[int, str | None] = dict.fromkeys([*range(32), *range(127, 160)])
_TABLE.update(dict.fromkeys(code for low, high in FORMAT_RANGES for code in range(low, high + 1)))
_TABLE.update({ord(char): " " for char in SPACES})
# a lone surrogate, which a path with a byte that is not UTF-8 leaves in text, shows as U+FFFD
_TABLE.update(dict.fromkeys(range(0xD800, 0xE000), "\ufffd"))
_LINES = {**_TABLE, ord("\n"): "\n"}
_LINT_TABLE = {**_TABLE, ord(LINT_OPEN): LINT_OPEN, ord(LINT_CLOSE): LINT_CLOSE}
_LINT_LINES = {**_LINES, ord(LINT_OPEN): LINT_OPEN, ord(LINT_CLOSE): LINT_CLOSE}
BOLD = re.compile(
    r"(?:^|(?<=[\s(\[\"'.,;:!?]))\*\*(?=[^\W_])([^*\n]*?[^\W_]|[^\W_])\*\*(?=$|[\s)\]\"'.,;:!?])",
    re.M,
)
CODE = re.compile(r"`[^`\n]*`")
MARK = "\x00"  # stands for a removed escape until the gap rule runs


def _gap(text: str, table: dict) -> str:
    """Remove characters by the table. A removed character between two non-space characters
    becomes a space, so words never join."""
    out: list[str] = []
    removed = False
    for char in text:
        mapped = table.get(ord(char), char)
        if mapped is None:
            removed = True
            continue
        if removed and out and not out[-1].isspace() and not mapped.isspace():
            out.append(" ")
        removed = False
        out.append(mapped)
    return "".join(out)


def safe(text: str, lines: bool = False) -> str:
    """Terminal-safe text. Escape sequences go whole, controls and the listed format and
    direction characters go, and whitespace controls become spaces, or line breaks stay when
    `lines`. CR and CRLF are line breaks."""
    if text.isprintable():
        return text
    text = ESCAPE.sub(MARK, text.replace("\r\n", "\n").replace("\r", "\n"))
    if lint_mode():  # the lint's own marks around cleaned text pass, so they reach the output
        return _gap(text, _LINT_LINES if lines else _LINT_TABLE)
    return _gap(text, _LINES if lines else _TABLE)


def unbold(text: str) -> str:
    """Strip `**x**` pairs closed on one line outside code spans. The pairs are found on a copy
    where each code span is a run of a control character, which is no boundary and which terminal
    safety already took out of the text, so a pair touching a code span keeps its stars and no
    literal text can pass for a held span."""
    masked = CODE.sub(lambda found: "\x01" * len(found.group()), text)
    parts, at = [], 0
    for found in BOLD.finditer(masked):
        parts += [text[at : found.start()], text[found.start(1) : found.end(1)]]
        at = found.end()
    return "".join(parts) + text[at:]


def home_folders() -> list[str]:
    """The home folder as it is named and as it really is, longest first. A home of one
    character (the root) is never one."""
    return list(_forms(os.path.expanduser("~")))


@functools.lru_cache(maxsize=4)
def _forms(named: str) -> tuple[str, ...]:
    found = {named, os.path.realpath(named)}
    folders = (folder.rstrip("/") for folder in found if len(folder) > 1)
    return tuple(sorted(folders, key=len, reverse=True))


_NOT_NAME = r"\s/'\"`<>()\[\]{}|\\,!?*" + chr(59) + chr(58)  # no prose punctuation in a name
_C = rf"(?:[^{_NOT_NAME}]|'(?=\w))"  # a name character, an apostrophe inside a word included
_WORD = rf"{_C}+"
_PARTICLE = "(?:van|von|der|den|de|del|della|di|da|la|le|bin|ibn|al|el|st|ter|ten)"
_NAME_WORD = rf"(?:[A-Z\u00c0-\u00de]{_C}*|{_PARTICLE})"  # a capital word or a particle
# Any account. A name of up to four words counts when each word after the first starts with a
# capital or is a name particle such as van, and a slash or the line's end follows the last. Prose
# and a relative path after a home stay. A capitalised relative path right after a home is taken
# for part of the name, which hides a name before it shows one.
ACCOUNT_SPACED = (
    rf"/(?:home|Users)/{_WORD}(?:[ ]{_NAME_WORD}){{1,3}}"
    rf"(?=/|[\s.,]*(?:[)'\"`\]}}>]|\n|$)|[.,!?{chr(59)}{chr(58)}](?=\s))"  # or a mark, then a space
)
ACCOUNT_HOME = rf"/(?:home|Users)/{_C}*[^{_NOT_NAME}.]"
# A Windows account folder under a drive letter's Users folder, with either slash, or the same
# folder seen from WSL under /mnt and the drive letter. A name may hold spaces when a path
# separator follows it, and otherwise ends at the first space.
_WIN_BAD = r"\\/*?\"<>|\r\n'`()\]}" + chr(58)
# One character of a spaced name. An apostrophe inside a word and a short parenthesis pair belong
# to a name, as in a surname with an apostrophe or a name with a note after it. An opening
# square bracket counts as a plain character only when no closing one follows, so a pair is
# read whole.
_WIN_CH = (
    rf"(?:[^{_WIN_BAD}\[]|\[(?![^{_WIN_BAD}]{{0,30}}\])|'(?=\w)"
    rf"|\([^{_WIN_BAD}]{{1,30}}\)|\[[^{_WIN_BAD}]{{1,30}}\])"
)
_END = r"(?=[\s.,]*(?:[)'\"`\]}>]|\n|$))"  # a closing quote or bracket, or the line's end, follows
WINDOWS_HOME = re.compile(
    rf"(?<![\w.~$-])(?:[A-Za-z]{chr(58)}|/mnt/[A-Za-z])[\\/]+(?i:Users)[\\/]+"
    rf"(?:{_WIN_CH}{{1,64}}(?=[\\/])"  # a name with spaces, a separator follows
    # the path ends at the name
    rf"|{_WIN_CH}{{0,63}}(?:[^{_WIN_BAD}\s,.;]|\([^{_WIN_BAD}]{{1,30}}\)"
    rf"|\[[^{_WIN_BAD}]{{1,30}}\]){_END}"
    rf"|[^{_WIN_BAD}\s,.;]{{1,64}})"
)
# A shell home of a named account, as in ~name/x. A name starts with a letter or underscore, so
# ~5 and ~+ and ~- stay, and a path needs the slash, so a bare ~word in prose stays.
NAMED_HOME = re.compile(rf"(?<![\w.~$/-])~[^\W\d](?:[^{_NOT_NAME}~]|'(?=\w))*(?=/)")


_FILE_URL = re.compile(r"(?i:file)://[^\s'\"<>()\[\]{}|^`\\]*")
_ESCAPES = re.compile(r"(?:%[0-9A-Fa-f]{2})+")
_KEEP_ESCAPED = frozenset(" /%?#<>\"'()[]{}|^`\\")


def decode_file_urls(text: str) -> str:
    """Each `file://` link with its percent escapes read in any case, so a home folder is found by
    the path it means. A character that would change what the link says (a space, a slash, a
    percent, a bracket or quote, a control) stays escaped, in upper case."""

    def one(run: re.Match) -> str:
        raw = bytes(int(part, 16) for part in run.group(0).split("%")[1:])
        out, byte_at = [], 0
        for char in raw.decode("utf-8", "replace"):
            width = len(char.encode("utf-8")) if char != "\ufffd" else 1
            if char in _KEEP_ESCAPED or char == "\ufffd" or not char.isprintable():
                out.append("".join(f"%{b:02X}" for b in raw[byte_at : byte_at + width]))
            else:
                out.append(char)
            byte_at += width
        return "".join(out)

    return _FILE_URL.sub(lambda link: _ESCAPES.sub(one, link.group(0)), text)


def _home_in_link(link: str) -> str:
    """One file link, with a home folder in it made `~` by the path the link decodes to. A link
    that holds no home is returned exactly as it was written."""
    decoded = decode_file_urls(link)
    cleaned = home(decoded, links=False)
    return cleaned if cleaned != decoded else link


def home(text: str, links: bool = True) -> str:
    """Every home folder written as ~, this account's whether named or real, any other
    account's under /home or /Users, and a Windows account's under Users, so no user name
    shows. A path in single quotes keeps its tilde outside them, so a command that holds one
    still runs, as in ~/'my notes/x'."""
    if links and "file://" in text.lower() and "%" in text:
        text = _FILE_URL.sub(lambda link: _home_in_link(link.group(0)), text)
    if "users" in text.lower():
        text = WINDOWS_HOME.sub("~", text)
    if "~" in text:
        text = NAMED_HOME.sub("~", text)
    if (
        "/home/" not in text
        and "/Users/" not in text
        and not any(folder in text for folder in home_folders())
    ):
        return text
    names = "|".join([ACCOUNT_SPACED, *map(re.escape, home_folders()), ACCOUNT_HOME])
    here = f"(?:{names})"
    text = re.sub(
        rf"(?<![\w.~$-])'{here}(?:(/)|')", lambda found: "~/'" if found.group(1) else "~", text
    )
    return re.sub(rf"(?<![\w.~$-]){here}(?![\w-]|\.\w)", "~", text)


def folder_name(path: str) -> str:
    """A folder's own name after the home rule, so a home folder is "~" and never its account."""
    return home(path.rstrip("/")).rsplit("/", 1)[-1] or path


def fold(text: str) -> str:
    return " ".join(text.split())


PASTE = re.compile(
    r"<pasted_content(?:\s[^>]*)?>((?:(?!<pasted_content[\s>]).)*?)</pasted_content(?:\s[^>]*)?>",
    re.DOTALL,
)
ELLIPSIS = "\u2026"


def pastes_marked(text: str) -> str:
    """Each paste as its marker, a paste inside a paste included, so no pasted words show and a
    second pass changes nothing."""
    while True:
        marked = PASTE.sub(PASTED, text)
        if marked == text:
            return text
        text = marked


def overwrite(text: str) -> str:
    """Carriage returns applied as a terminal draws them, so a progress bar leaves its last
    state. Each line is built from its pieces, and a later piece covers the start of the line,
    keeping the tail of a longer earlier one. CRLF is a line break."""
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        built = ""
        for piece in line.split("\r"):
            built = piece + built[len(piece) :]
        lines.append(built)
    return "\n".join(lines)


def lines(raw: str) -> str:
    """Several lines of text as the NOTE profile cleans them, with the line breaks kept, for a
    reader that cuts a window out of them before it shows one line (a search excerpt)."""
    return home(secrets.mask(unbold(safe(raw, lines=True))))


def _note(raw: str, init: bool) -> str:
    # masked while its lines are apart, so an empty value never takes the next line's word
    text = fold(unbold(secrets.mask(safe(raw, lines=True))))
    if init and text.startswith(INIT_MARK + " "):
        text = text[len(INIT_MARK) + 1 :]
    return home(text)


def excerpt(raw: str) -> str:
    """One line for a message on a screen. The first real sentence, with pastes as a marker and
    heading, list, link and emphasis marks dropped, then cleaned as a note. A message with more
    after that sentence ends in an ellipsis, so the screen never passes for the whole message.
    Every surface that shows one names the message's ID beside it, and `tabstop show` opens it."""
    from tabstop.render import text as render_text

    body = secrets.mask(safe(raw, lines=True))
    body = render_text.plain_markdown(pastes_marked(body))
    sentence = render_text.first_real_sentence(body)
    shown = _note(sentence, False)
    whole = fold(body)
    if whole.partition(sentence)[2].strip():
        shown = shown.rstrip(".") + ELLIPSIS
    return shown


def lint_mode() -> bool:
    """Lint mode marks cleaned user text so the output lint can tell it from program prose. It
    needs a scratch store named in TABSTOP_DB, so a person's own runs never carry the marks."""
    return os.environ.get("TABSTOP_LINT") == "1" and bool(os.environ.get("TABSTOP_DB"))


def clean(raw: str, profile: str, init: bool = False) -> str:
    """The text a field shows, by its profile, between lint marks in lint mode."""
    text = home(_clean(raw, profile, init))
    return f"{LINT_OPEN}{text}{LINT_CLOSE}" if text and lint_mode() else text


def _clean(raw: str, profile: str, init: bool = False) -> str:  # noqa: PLR0911 (one per profile)
    """The text a field shows, by its profile. `init` says the note came from an init import,
    so its exact provenance prefix goes."""
    if profile == "FULL":
        return secrets.mask(safe(raw, lines=True))
    if profile == "DETAIL":
        return secrets.hide_secret(fold(safe(raw)))
    if profile in ("LABEL", "COMMIT"):
        return fold(secrets.mask(safe(raw, lines=True)))
    if profile == "COMMAND":
        return fold(secrets.mask(safe(overwrite(raw), lines=True)))
    if profile == "EXCERPT":
        return excerpt(raw)
    if profile == "POINT":
        return secrets.mask(_note(raw, init))
    if profile == "NOTE":
        return _note(raw, init)
    raise ValueError(f"unknown profile {profile}")


# Admission. The set is listed code points, so no unicodedata call is needed.
ADMIT = 1  # a change to the set below needs a new number and a changelog line
_SPACE_CODES = (
    *range(0, 33),  # ASCII controls and the space
    *range(127, 161),  # delete, the C1 controls and the no-break space
    0x1680,
    *range(0x2000, 0x200B),
    0x2028,
    0x2029,
    0x202F,
    0x205F,
    0x3000,
)
_FORMAT_CODES = tuple(code for low, high in FORMAT_RANGES for code in range(low, high + 1))
_ZERO_WIDTH_JOINERS = (0x200C, 0x200D)
ADMIT_REMOVED = frozenset(
    chr(code) for code in (*_SPACE_CODES, *_FORMAT_CODES, *_ZERO_WIDTH_JOINERS, *map(ord, "*_#>-`"))
)


def admit(text: str) -> bool:
    """Whether a new note line is kept. A note whose text is empty once the listed characters go
    is refused. It is never edited, so what is stored is what was written."""
    return any(char not in ADMIT_REMOVED for char in ESCAPE.sub("", text))


# Flags. They go to the session, never to a user screen, and never rewrite.
MAX_NOTE_WORDS = 20
STYLE_STARTS = ("You may", "You want", "You're considering", "You’re considering")
RELATIVE_DAYS = (
    "today",
    "tonight",
    "tomorrow",
    "yesterday",
    "next week",
    "next month",
    "last week",
    "this week",
    "when back",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
COPIED_WORDS = 8  # a run of this many words from the card or a shown note is copied text
_PROSE_DROP = (re.compile(r"`[^`]*`"), re.compile(r"\S+://\S+"))


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", text.lower()).split()


def _copied(words: list[str], context: list[str]) -> bool:
    if len(words) < COPIED_WORDS:
        return False
    for line in context:
        other = _words(line)
        grams = {" ".join(other[at : at + COPIED_WORDS]) for at in range(len(other))}
        if any(" ".join(words[at : at + COPIED_WORDS]) in grams for at in range(len(words))):
            return True
    return False


def flags(raw: str, note_type: str, context: dict | None = None) -> list[str]:  # noqa: ARG001 - kept so every caller passes the note type
    """The note style rules a note's words break, as short phrases, checked mechanically. Code in
    backticks, clock times, file:line references and links are not prose, so their colons count
    for nothing. `context` holds `same`, the folded texts of the standing notes of the same type and
    project, and `card`, the lines the session was shown, for the duplicate and copy checks."""
    context = context or {}
    text = fold(safe(raw))
    prose = text
    for pattern in _PROSE_DROP:
        prose = pattern.sub("", prose)
    found = []
    if re.search(r":(?=\s|$)", prose):
        found.append("a colon inside the sentence")
    if ";" in prose:
        found.append("a semicolon")
    words = len(text.split())
    if words > MAX_NOTE_WORDS:
        found.append(f"{words} words, more than {MAX_NOTE_WORDS}")
    elif words > 1 and _sentences(prose) > 1:
        found.append("more than one sentence")
    start = next((lead for lead in STYLE_STARTS if text.startswith(lead)), "")
    if start:
        found.append(f"the opening words {start}")
    elif re.match(r"you\b", text, re.I):
        found.append("the opening word You")
    lowered = " " + prose.lower() + " "
    if any(f" {day} " in lowered.replace(",", " ").replace(".", " ") for day in RELATIVE_DAYS):
        found.append("a relative day, which will read wrong later")
    if text and text in context.get("same", ()):
        found.append("the same words as a note that already stands")
    if _copied(_words(text), list(context.get("card", ()))):
        found.append("words copied from the notes Tabstop showed you")
    return found


def _sentences(text: str) -> int:
    return len(re.findall(r"[.?!](?=\s+[A-Z0-9])", text)) + 1


def emitted(text: str) -> str:
    """The last pass for written text. The lint marks go outside lint mode, and a known secret
    value that reached this far is masked."""
    if (LINT_OPEN in text or LINT_CLOSE in text) and not lint_mode():
        text = text.replace(LINT_OPEN, "").replace(LINT_CLOSE, "")
    # Keyed and flagged values were masked at their sink while their lines were apart, so this
    # pass masks only token shapes and never takes a word that wrapping put after a key.
    return home(secrets.mask_shapes(text))

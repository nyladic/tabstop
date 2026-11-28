"""Search results as rows: matching notes and messages, with the searched words marked."""

import re

from tabstop.core import textclean
from tabstop.store.refs import short_ref
from tabstop.store.search import term_label

from .grid import Grid, point
from .text import (
    cells,
    day_word,
    note_text,
    sentence_end,
    shown,
    state_label,
    without_pastes,
)

NOTE_LABELS = {"state": "stopped at", "decided": "decided", "rule": "rule"}
MESSAGE_LABELS = {"you": "asked", "ai": "answered", "script": "script"}
LISTED = 3  # notes, and messages, a search shows before "and N more"


def match_pattern(terms: list[str]):
    """Match the searched words as whole words in any case, longest first; None without words."""
    words = sorted({term for term in terms if term}, key=len, reverse=True)
    if not words:
        return None
    return re.compile("|".join(f"(?<![^\\W_]){re.escape(word)}(?![^\\W_])" for word in words), re.I)


def around_match(text: str, pattern, room: int) -> str:
    """Cut a message to one line of `room` columns that shows its first matching word."""
    line = " ".join(text.split())
    room = max(room, 8)
    if cells(line) <= room:
        return line
    found = pattern.search(line) if pattern else None
    begin = 0
    if found and cells(line[: found.start()]) > room // 2:
        begin = max(found.start() - room // 4, 0)
        space = line.find(" ", begin, found.start())
        begin = space + 1 if space != -1 else begin
    for reserve in (bool(begin), bool(begin) + 1):
        used, end = reserve, begin
        while end < len(line) and used + cells(line[end]) <= room:
            used, end = used + cells(line[end]), end + 1
        if end >= len(line):
            break
    tail = "…" if end < len(line) else ""
    return ("…" if begin else "") + line[begin:end].rstrip() + tail


EXCERPT_CHARS = 300  # a sentence longer than this is shown as a window of this size


def search_excerpt(raw: str, pattern) -> str:
    """A message's search excerpt. It is the excerpt profile centred on the sentence that holds
    the match, so pastes show as their marker, list, heading and link marks go, and it ends in an
    ellipsis when the message goes on."""
    from tabstop.render.text import plain_markdown

    body = textclean.lines(plain_markdown(without_pastes(shown(raw))))
    cut = excerpt(body, pattern)
    whole = " ".join(body.split())
    more = bool(cut) and not cut.endswith(textclean.ELLIPSIS) and not whole.endswith(cut)
    found = note_text(cut)
    if more:  # more follows in the message, decided before cleaning so lint marks change nothing
        close = textclean.LINT_CLOSE if found.endswith(textclean.LINT_CLOSE) else ""
        found = found.removesuffix(close).rstrip(".") + close + textclean.ELLIPSIS
    return found


def excerpt(text: str, pattern) -> str:
    """The sentence of a message that holds its first match, or a window of whole words around the
    match, with "…" on each cut side, when that sentence is longer than EXCERPT_CHARS.

    A search lists pointers; `tabstop show <id>` reads the whole turn.
    """
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    found = next((m for line in lines if pattern and (m := pattern.search(line))), None)
    line = found.string if found else (lines[0] if lines else "")
    at = found.start() if found else 0
    begin = 0
    while (end := sentence_end(line, begin)) <= at and end < len(line):
        begin = end + 1 if line[end : end + 1] == " " else end
        while line[begin : begin + 1] == " ":
            begin += 1
    sentence = line[begin:end]
    if len(sentence) <= EXCERPT_CHARS:
        return sentence
    hit = at - begin
    end_of_match = hit + len(found.group(0)) if found else 0
    start = max(hit - EXCERPT_CHARS // 3, 0)
    if start:
        start = sentence.rfind(" ", 0, start) + 1  # a word is never cut: begin at its start
    stop = max(start + EXCERPT_CHARS, end_of_match)
    if stop < len(sentence):
        space = sentence.find(" ", stop)  # and end at the end of the word that holds the limit
        stop = space if space != -1 else len(sentence)
    leading, trailing = "…" if start else "", "…" if stop < len(sentence) else ""
    return leading + sentence[start:stop].strip() + trailing


def marker(pattern, mark):
    """A function that puts `mark` around every searched word of a line."""
    if pattern is None:
        return lambda text: text
    return lambda text: pattern.sub(lambda found: mark(found.group(0)), text)


def note_items(notes: list, distinct: int, mode: str, today, names: dict) -> list[tuple]:
    """Rows for the notes a search found: the type as the label, then text, ID and day."""
    items = []
    for note, held, _version in notes:
        said = f" (matched {len(held)} of {distinct})" if mode == "partial" else ""
        text = note_text(note.text, note.session) + said
        project = names.get(note.project, "-")
        label = state_label(note.at, today) if note.type == "state" else NOTE_LABELS[note.type]
        items.append((project, label, point(text), note.ref, day_word(note.at, today)))
    return items


def message_items(rows: list[dict], today, pattern) -> list[tuple]:
    """Rows for messages: who said it, the sentence with the match, ID and day."""
    items = []
    for row in rows:
        ident = short_ref(row["ref"]) + (" codex" if row["codex"] else "")
        text = search_excerpt(row["text"], pattern)
        day = day_word(row["at"], today)
        items.append((row["project"], MESSAGE_LABELS[row["who"]], text, ident, day))
    return items


def more_item(count: int, command: str) -> list[tuple]:
    """The line saying how many results were left out, and the command that lists them."""
    return [("", "", f"and {count} more in {command}")] if count > 0 else []


def word_match_items(
    results: list, distinct: int, today, pattern, hidden: frozenset | set = frozenset()
) -> list[list[tuple]]:
    """Messages that hold only some of the words, one group for each run of the same words."""
    groups: list[list[tuple]] = []
    last = None
    for row, held in results:
        if held != last:
            words = ", ".join(term_label(term) for term in held if term.lower() not in hidden)
            shown = f" ({words})" if words else ""
            groups.append([("", "", f"matched {len(held)} of {distinct}{shown}")])
            last = held
        groups[-1] += message_items([row], today, pattern)
    return groups


def lay_out(lay: Grid, items: list[tuple], paint, shorten) -> list[str]:
    """Print items as rows. Any with an ID are marked with `paint`; "and N more" rows are not."""
    lines: list[str] = []
    for name, label, text, *right in items:
        shown_name = shorten(name) if name else ""
        lines += lay.row(  # type: ignore[misc]  # `right` is at most ident and date
            label, text, *right, name=shown_name, paint=paint if right else None
        )
    return lines

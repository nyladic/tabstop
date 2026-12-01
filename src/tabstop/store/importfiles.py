"""Blank erased text in the files an older version kept in the imports folder."""

import json
import os
import re
from pathlib import Path

from tabstop.core import jsontext
from tabstop.core.notes import parse_reply

from .atomic import write_private
from .paths import imports_dir

# A line of the wrong shape is kept. A folder or file that cannot be listed, read or replaced is not
# skipped, because erased text could stay in it, so the failure reaches settle_files, which
# keeps the rewrite owed for a retry. Every other file is still handled first.
WRONG_SHAPE = (ValueError, KeyError, IndexError, TypeError, AttributeError)


def import_files() -> tuple[list[Path], OSError | None]:
    """Every `*/*.jsonl` plain file one level down in the imports folder, sorted, and the first
    error met listing it. A missing imports folder is empty, not an error. Path.glob is not used,
    because it skips a folder it cannot read without saying so. A linked folder or file is
    skipped."""
    found: list[Path] = []
    failure: OSError | None = None
    try:
        with os.scandir(imports_dir()) as top:
            folders = sorted(entry.path for entry in top if entry.is_dir(follow_symlinks=False))
    except FileNotFoundError:
        return [], None
    except OSError as error:
        return [], error
    for folder in folders:
        try:
            with os.scandir(folder) as entries:
                found += [
                    Path(entry.path)
                    for entry in entries
                    if entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False)
                ]
        except FileNotFoundError:
            continue  # gone since the listing, so nothing is left in it
        except OSError as error:
            failure = failure or error
    return sorted(found), failure


def scrub_imports(refs: set[str]) -> None:
    """Blank an erased message in what init kept: its text and every note written in it. Each note
    line stays as a line, so the other messages keep their note IDs. A file is replaced in one
    step, and a file already blanked is left as it is, so this can run again after an interruption.
    A scrub is owed here, so a damaged line is removed, meaning one whose bytes are not valid UTF-8
    or that core/jsontext cannot parse for any reason, including nesting too deep, since such a line
    may hold any part of erased text and cannot be read to tell. A line that parses is decoded and
    its IDs are checked on the decoded values. A valid line of any other type or shape, such as a
    tool call or a summary, is kept. Files are always read line by line.
    Raises OSError after handling every file it could, when any folder or file could not be listed,
    read or written, so the rewrite stays owed.
    """
    paths, failure = import_files()
    for path in paths:
        try:
            _handle(path, refs, _scrub_line, owed=True)
        except OSError as error:
            failure = failure or error
    if failure:
        raise failure


def _lines(raw: bytes) -> list[bytes]:
    """The non-blank lines of a file, split on the bytes so that a bad byte can only hurt its own
    line. Imports are JSONL, one record per line, so a file is never read as one document."""
    return [piece for piece in (line.strip() for line in raw.split(b"\n")) if piece]


def _parsed(piece: bytes) -> str | None:
    """The line as text, or None when it is damaged. A line is damaged when core/jsontext cannot
    parse it for any reason, whether bad UTF-8, a syntax error or nesting too deep to read."""
    try:
        text = piece.decode("utf-8")
        jsontext.loads(text)
    except ValueError:  # BadJSON, TooDeep and a bad byte are all ValueError
        return None
    return text


def _handle(path: Path, refs: set[str], shaped, owed: bool) -> None:
    """Rewrite one file line by line. `shaped(line, refs)` returns the rewritten line, or None for
    a line of another shape, which is kept. It reads the decoded line, so an ID written in JSON
    escapes is still found. A damaged line, one `_parsed` cannot read, is removed when a scrub is
    `owed` and kept otherwise. A bad byte damages only its own line."""
    chunks = _lines(path.read_bytes())
    kept = []
    for chunk in chunks:
        text = _parsed(chunk)
        if text is None:
            if owed:  # a damaged line cannot be read at all, so it is removed
                continue
            kept.append(chunk)
            continue
        out = shaped(text, refs)
        kept.append(chunk if out is None else out.encode())
    if kept != chunks:
        write_private(path, b"".join(line + b"\n" for line in kept))


def _gone(block) -> dict:
    """A block with everything it held removed, keeping only its type. A text block keeps an empty
    text, so the message still reads as a message."""
    kind = block.get("type") if isinstance(block, dict) else None
    kind = kind if isinstance(kind, str) else ""
    return {"type": kind, "text": ""} if kind == "text" else {"type": kind}


def _blanked_first(block: dict, event_ref: str) -> dict:
    """The first block of an erased message. Its note lines stay as lines that read "(erased)", so
    the other messages keep their note IDs, and every other line is empty."""
    text = block["text"]
    lines = text.splitlines()
    notes, _ = parse_reply(text, event_ref)
    blanked = [""] * (len(lines) - len(notes))
    blanked += [f"tabstop {note.type}: (erased)" for note in notes]
    return {**_gone(block), "text": "\n".join(blanked)}


WIPE_DEPTH = 64


def _wipe(value, depth: int = 0):
    """The same value with every string in it empty, whatever its shape. Keys, numbers and the
    shape of lists and objects stay. Anything nested deeper than WIPE_DEPTH is dropped to an empty
    string, so no shape can make the walk fail or keep a string."""
    if isinstance(value, str):
        return ""
    if depth >= WIPE_DEPTH:
        return ""
    if isinstance(value, list):
        return [_wipe(item, depth + 1) for item in value]
    if isinstance(value, dict):
        return {key: _wipe(item, depth + 1) for key, item in value.items()}
    return value


def _text_of(content) -> str:
    """The text blocks of a message's content joined, taking only blocks whose text is a string, so
    an odd block cannot stop the note lines in the others from being read."""
    if isinstance(content, str):
        return content.strip()
    parts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block["text"], str)
    ]
    return "\n".join(parts).strip()


def _blanked(content, event_ref: str):
    """The content of an erased message, empty of text. A string, or a list of blocks of which the
    first text block keeps its note lines as "(erased)", and any other shape is wiped whole."""
    if isinstance(content, str):
        return ""
    if not isinstance(content, list):
        return _wipe(content)
    blanked = [_gone(block) for block in content]
    first = content[0] if content else None
    if (
        isinstance(first, dict)
        and first.get("type") == "text"
        and isinstance(first.get("text"), str)
    ):
        blanked[0] = _blanked_first(first, event_ref)
    return blanked


def _erased_by_note(event_ref, message, refs: set[str]) -> bool | None:
    """Whether a note written in the message is erased, or None when the message is of a shape
    that is not read."""
    try:
        content = message["content"]
        if not isinstance(event_ref, str) or not isinstance(content, (str, list)):
            return None
        notes, _ = parse_reply(_text_of(content), event_ref)
    except WRONG_SHAPE:
        return None
    return any(note.ref in refs for note in notes)


def _scrub_line(line: str, refs: set[str]) -> str | None:
    """Blank a message that is erased, whether by its own ID or by a note written in it. The own ID
    is checked first and on its own, so nothing about the content can keep the line. Every string
    in it goes, whatever the shape of its content: a string, any number of text blocks, a tool
    result or any other block. The first text block keeps its note lines as "(erased)". A message
    erased by a note only is read tolerantly, a block of an odd shape being passed over."""
    try:  # a line of the wrong shape is not ours to rewrite
        entry = jsontext.loads(line)
    except ValueError:
        return None
    if not isinstance(entry, dict):
        return None
    event_ref = entry.get("uuid")
    message = entry.get("message")
    own = isinstance(event_ref, str) and event_ref in refs
    if not own:
        by_note = _erased_by_note(event_ref, message, refs)
        if by_note is None:
            return None
        if not by_note:
            return line
    if isinstance(message, dict) and "content" in message:
        try:
            blanked = _blanked(message["content"], str(event_ref))
        except WRONG_SHAPE:
            blanked = _wipe(message["content"])
        if blanked == message["content"]:
            return line
        message["content"] = blanked
    else:
        entry["message"] = _wipe(message)
    return json.dumps(entry)


NAMED_ERASED = re.compile(r"^tabstop\[[^\]\s]*\] (\w+): \(erased\)$")


def unname_erased(refs: set[str]) -> bool:
    """Drop the project name from every erased note line an earlier build left in an imported file.
    Only a message whose own ref or whose note ref is in `refs` is looked at, and only the lines of
    its closing note block, so a line elsewhere that happens to read like one stays. When something
    was erased, a damaged line is removed, as in `scrub_imports`. A file without such a line is not
    rewritten. Returns False when any folder or file could not be listed, read or written, so the
    caller does not mark the work done and tries again later. It never raises for those, so a store
    still opens."""
    paths, failure = import_files()
    for path in paths:
        try:
            _handle(path, refs, _unname_line, owed=bool(refs))
        except OSError as error:
            failure = failure or error
    return failure is None


def _unname_line(line: str, refs: set[str]) -> str | None:
    try:
        entry = jsontext.loads(line)
        block = entry["message"]["content"][0]
        body = block["text"].rstrip()
        tail = block["text"][len(body) :]
        notes, _ = parse_reply(body, entry["uuid"])
        if entry["uuid"] not in refs and not any(note.ref in refs for note in notes):
            return line
        lines = body.splitlines()
        start = len(lines) - len(notes)
        fixed = [
            NAMED_ERASED.sub(lambda found: f"tabstop {found.group(1)}: (erased)", name)
            if number >= start
            else name
            for number, name in enumerate(lines)
        ]
    except WRONG_SHAPE:
        return None
    if fixed == lines:
        return line
    block["text"] = "\n".join(fixed) + tail
    return json.dumps(entry)

"""Blank erased text in the files an older version kept in the imports folder."""

import json
import re

from tabstop.core.notes import parse_reply

from .atomic import write_private
from .paths import imports_dir


def scrub_imports(refs: set[str]) -> None:
    """Blank an erased message in what init kept: its text and every note written in it. Each note
    line stays as a line, so the other messages keep their note IDs. A file is replaced in one
    step, and a file already blanked is left as it is, so this can run again after an interruption.
    """
    for path in sorted(imports_dir().glob("*/*.jsonl")):
        entry = json.loads(path.read_text())
        event_ref = entry["uuid"]
        block = entry["message"]["content"][0]
        lines = block["text"].splitlines()
        notes, _ = parse_reply(block["text"], event_ref)
        if event_ref not in refs and not any(note.ref in refs for note in notes):
            continue
        start = len(lines) - len(notes)
        blanked = [""] * start
        for note in notes:
            blanked.append(f"tabstop {note.type}: (erased)")
        if blanked != lines:
            block["text"] = "\n".join(blanked)
            write_private(path, json.dumps(entry) + "\n")




NAMED_ERASED = re.compile(r"^tabstop\[[^\]\s]*\] (\w+): \(erased\)$")


def unname_erased(refs: set[str]) -> None:
    """Drop the project name from every erased note line an earlier build left in an imported file.
    Only a message whose own ref or whose note ref is in `refs` is looked at, and only the lines of
    its closing note block, so a line elsewhere that happens to read like one stays. A file without
    such a line is not rewritten."""
    for path in sorted(imports_dir().glob("*/*.jsonl")):
        try:
            entry = json.loads(path.read_text())
            block = entry["message"]["content"][0]
            body = block["text"].rstrip()
            tail = block["text"][len(body) :]
            notes, _ = parse_reply(body, entry["uuid"])
            if entry["uuid"] not in refs and not any(note.ref in refs for note in notes):
                continue
            lines = body.splitlines()
            start = len(lines) - len(notes)
            fixed = [
                NAMED_ERASED.sub(lambda found: f"tabstop {found.group(1)}: (erased)", line)
                if number >= start
                else line
                for number, line in enumerate(lines)
            ]
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            continue
        if fixed != lines:
            block["text"] = "\n".join(fixed) + tail
            write_private(path, json.dumps(entry) + "\n")

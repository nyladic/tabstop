"""The rules for a to-do item and for a note added by command, and who ran the command."""

import os
from datetime import datetime, timedelta

from tabstop.core import secrets, textclean

MAX_CHARS = 200
OLDER_AFTER = timedelta(days=14)
NOTE_TYPES = ("now", "decided", "rule")


def who(env=None) -> str:
    """Say who ran the command, from what the tool sets in its shell. Codex is checked first,
    because a Codex run started from inside Claude Code still carries Claude Code's variable.
    """
    env = os.environ if env is None else env
    if env.get("CODEX_THREAD_ID") or env.get("CODEX_CI"):
        return "Codex"
    if env.get("CLAUDECODE") == "1":
        return "Claude"
    return "you"


def secret_reason(raw: str) -> str:
    """The reason text is refused for looking like a key or password, or an empty string."""
    seen = textclean.safe(raw, lines=True)
    # the secret detector masks what it finds, so a change is a find; asking whether the marker
    # appeared would pass a text that already carried the marker itself
    if secrets.mask(seen) != seen:
        return "it looks like a key or a password"
    return ""


def item_text(raw: str) -> tuple[str, str]:
    """Check a to-do item's words. Return the text to store and no reason, or no text and why not.

    The text is cleaned once here, so what is stored and everything printed from it is the same
    words, with a home path written as ~.
    """
    text = raw.strip()
    cleaned = textclean.clean(text, "NOTE") if text else ""
    problems = (
        (not text, "there is no text"),
        (len(text.splitlines()) > 1, "it is not one line"),
        (len(text) > MAX_CHARS, f"it is {len(text)} characters, more than {MAX_CHARS}"),
        (bool(text) and bool(secret_reason(text)), "it looks like a key or a password"),
        (not textclean.admit(cleaned), "it has no readable words"),
        (len(cleaned) > MAX_CHARS, f"it is {len(cleaned)} characters, more than {MAX_CHARS}"),
    )
    reason = next((why for found, why in problems if found), "")
    return ("", reason) if reason else (cleaned, "")


def note_text(raw: str, note_type: str) -> tuple[str, str]:
    """Check a note added by command with the rules a session's notes follow."""
    text, reason = item_text(raw)
    if reason:
        return "", reason
    broken = textclean.flags(text, note_type)
    if broken:
        return "", "it breaks the note rules with " + ", ".join(broken)
    return text, ""


def with_stop(text: str) -> str:
    """A sentence ends in a full stop, a question mark or an exclamation mark."""
    return text if text.endswith((".", "?", "!")) else text + "."


def is_older(touched_at: str, now: datetime) -> bool:
    """Whether an item untouched since this moment moves to Older."""
    from tabstop.core.viewtypes import parse_time

    moment = parse_time(touched_at)
    return moment is not None and now - moment >= OLDER_AFTER

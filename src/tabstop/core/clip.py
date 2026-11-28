"""The one limit on stored free text: 2,000 characters, the last of them "…" when text was cut."""

STORED_CHARS = 2000


def stored(text: str, limit: int = STORED_CHARS) -> str:
    """Keep the first `limit` characters of text, ending in "…" when it was longer."""
    return text if len(text) <= limit else text[: limit - 1] + "…"

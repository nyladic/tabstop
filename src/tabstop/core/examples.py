"""The one fixed list of example notes that program text may show.

Hooks and the card tell a session how to write a note, and every example in that text comes
from here. The examples are neutral on purpose. They name no real project, person or idea, and
tests/test_public_hygiene.py checks that program text holds no example outside this list and that
no word from the store canaries or the owner's private word list appears in it.
"""

EXAMPLES = (
    ("now", "The invoice export works and its tests pass."),
    ("decided", "Invoices stay in SQLite, because it needs no server."),
    ("rule", "Claude runs the tests before every commit."),
)


def example(kind: str) -> str:
    """One example line for a note type, as it is written, without backticks."""
    text = next(text for name, text in EXAMPLES if name == kind)
    return f"tabstop {kind}: {text}"

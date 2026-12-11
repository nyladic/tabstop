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


def example(kind: str, projects: str = "") -> str:
    """One example line for a note type, as it is written, without backticks. `projects` is a tag
    such as `alpha,beta`."""
    text = next(text for name, text in EXAMPLES if name == kind)
    return f"tabstop {kind}{f' [{projects}]' if projects else ''}: {text}"


# How to say that a note is about other projects. The session start and the prompt hook both use it.
TAG_INSTRUCTION = (
    "When a note is about a project other than the one this session started in, name that project "
    "in the note. Write `tabstop KIND [alias,alias]: text`, as in "
    f"`{example('now', 'alpha,beta')}` Aliases in brackets are comma-separated with no spaces. "
    "The colon is required."
)
SESSION_INSTRUCTION_MAX_CHARS = 2000
TURN_INSTRUCTION_MAX_CHARS = 2000

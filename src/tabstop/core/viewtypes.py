"""The shapes every surface reads (`Status`, `Finding`, `View`) and the timestamp parser."""

from datetime import datetime, timezone

from tabstop.core import isotime
from tabstop.core.slim import dataclass, field
from tabstop.store.states import ActionState

WORK_NOTES = ("state", "decided")


REPLY_WARNINGS = ("not-at-end", "bad-line")


@dataclass(frozen=True)
class Status:
    """A note plus what computing its status found."""

    ref: str
    project: str
    type: str
    text: str
    target: str
    session: str
    at: str
    status: str
    turn: int = 0
    seq: int = field(default=0, compare=False)
    version: int = field(
        default=1, compare=False
    )  # 1 + the earlier notes it replaced, followed through accepted replacements
    labels: tuple[str, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class Finding:
    """Something a reader must see: a problem found while reading or while computing status."""

    project: str
    kind: str
    detail: str
    refs: tuple[str, ...] = ()
    at: str = ""  # Only a warning about one past reply has this, and only that kind ages out.


UNRESOLVED = ("unknown-project", "ambiguous-project")


def finding_refs(finding: Finding) -> tuple:
    """The notes a finding is about. A note whose bracket names no one project carries no refs, and
    its detail, built by Tabstop, starts with the note's ID."""
    if finding.refs or finding.kind not in UNRESOLVED:
        return finding.refs
    return (finding.detail.split(" ", 1)[0],)


@dataclass(frozen=True)
class View:
    """What every surface reads: one computed picture, keyed by note ID and project ID.

    Nothing here is stored.
    """

    statuses: list[Status]
    findings: list[Finding]
    names: dict[str, str]
    roots: dict[str, str]
    colliding_projects: set[str]
    unnoted: list[tuple[str, int, str, str]]
    replaced_by: dict[str, list[str]] = field(
        default_factory=dict
    )  # target -> the notes whose was: the resolver accepted
    closed_by: dict[str, list[str]] = field(
        default_factory=dict
    )  # open item -> the done: or decided: notes the resolver accepted
    states: dict[str, ActionState] = field(default_factory=dict)
    authorized: frozenset = (
        frozenset()
    )  # notes whose words a history, review or model message may use


def parse_known(value: str) -> datetime:
    """Read a timestamp the caller already knows is valid."""
    parsed = parse_time(value)
    assert parsed is not None
    return parsed


def parse_time(value: str) -> datetime | None:
    """Read a transcript timestamp, whose Z Python cannot read before 3.11.

    A missing one means the age is unknown.
    """
    try:
        parsed = isotime.parse(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

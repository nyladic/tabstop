"""Read the actions taken so far and the identities they apply to."""

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

from tabstop.core import isotime
from tabstop.core.notes import LEGACY_LENGTH, NOTE_ID
from tabstop.core.slim import dataclass, field


def erased_event_refs(db: sqlite3.Connection) -> set[str]:
    """What is erased, and the entries that carry an erased note."""
    from tabstop.core import testruns

    erased = erased_refs(db)
    return erased | testruns.parent_events(db, erased)


def legacy_form(ref: object) -> str | None:
    """The 9-character form a wide note ID was erased under before schema 16, else None. The one
    rule every erase gate uses for those old actions."""
    if isinstance(ref, str) and len(ref) > LEGACY_LENGTH and NOTE_ID.fullmatch(ref) is not None:
        return ref[:LEGACY_LENGTH]
    return None


class ErasedRefs(set):
    """The erased IDs. A wide note ID counts as erased when its old 9-character form was erased
    before schema 16, since an erased note left no row to widen that action by."""

    def __or__(self, other):
        return ErasedRefs(super().__or__(other))

    def __contains__(self, ref: object) -> bool:
        short = legacy_form(ref)
        return super().__contains__(ref) or (short is not None and super().__contains__(short))


def erased_refs(db: sqlite3.Connection) -> set[str]:
    """Return everything the user has erased, which every read must keep erased: each erased ID and
    each message an erase scrubbed (`erased_messages`, held here or not). The one set every writer
    of a message's text checks, so ingest, repair, Codex and import cannot disagree."""
    found = ErasedRefs(
        row["ref"] for row in db.execute("SELECT ref FROM actions WHERE action = 'erase'")
    )
    try:
        found.update(
            row["event_ref"] for row in db.execute("SELECT event_ref FROM erased_messages")
        )
    except sqlite3.OperationalError as error:  # a store from before schema 17 has no such table
        if "no such table" not in str(error):
            raise
    return found


def message_erased(db: sqlite3.Connection, event_ref: str) -> bool:
    """Whether an erase has scrubbed this message, held here or not. The one gate every write of a
    message's text passes: a note, a suggestion, a later bundle in any order."""
    return (
        db.execute(
            "SELECT 1 FROM erased_messages WHERE event_ref = ? UNION ALL "
            "SELECT 1 FROM actions WHERE action = 'erase' AND ref = ?",
            (event_ref, event_ref),
        ).fetchone()
        is not None
    )


def erased_sources(db: sqlite3.Connection) -> set[str]:
    """Every erased ID and every message an erased note was written in. Files kept outside the
    store are blanked for exactly these."""
    found = erased_refs(db)
    found |= {row["event_ref"] for row in db.execute("SELECT event_ref FROM erased_messages")}
    for ref in list(found):
        found |= {
            row["event_ref"]
            for row in db.execute(
                "SELECT event_ref FROM note_rows WHERE ref = ? UNION "
                "SELECT event_ref FROM peer_notes WHERE ref = ? AND event_ref != ''",
                (ref, ref),
            )
        }
    return found


@dataclass
class ActionState:
    """What the person's actions made of one ID. Visibility (forget, unforget) and completion (done,
    reopen) are independent, and an erase is final: later rows change nothing. `events` lists every
    action in the order it was recorded, as (id, at, action)."""

    erased: bool = False
    visible: bool = True
    person_done: bool = False
    events: list = field(default_factory=list)


# The one order of the actions on a register (visibility: forget and unforget, completion: done and
# reopen). The later moment wins, and at the same moment the higher rank, then the higher ID. The
# state a machine shows, the action it sends in an export and the test that decides whether a
# received action changes anything all use `order_key`, so two machines that exchange their actions
# end in one state, and a clock that steps back cannot split them.
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
RANK = {"done": 2, "reopen": 1, "forget": 2, "unforget": 1}
REGISTERS = {"done": "done", "reopen": "done", "forget": "visible", "unforget": "visible"}


def moment(at: str) -> int:
    """A time as whole microseconds since 1970, or 0 when it cannot be read."""
    try:
        parsed = isotime.parse(at)
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (parsed - EPOCH) // timedelta(microseconds=1)  # exact: no float rounding


def at_moment(micros: int) -> datetime:
    """The UTC time `moment` reads back as `micros`."""
    return EPOCH + timedelta(microseconds=micros)


def order_key(at: str, action: str, ident: int = 0) -> tuple[int, int, int]:
    return (moment(at), RANK[action], ident)


def winners(events) -> dict:
    """The action that wins each register among (id, at, action) events: register -> event."""
    best: dict = {}
    for event in events:
        register = REGISTERS.get(event[2])
        if register and (
            register not in best
            or order_key(event[1], event[2], event[0])
            > order_key(best[register][1], best[register][2], best[register][0])
        ):
            best[register] = event
    return best


def reduce_rows(rows) -> dict[str, ActionState]:
    """Reduce action rows (id, ref, at, action) in ID order to each ID's state. The one reducer: an
    erase is final, and each register shows its winner by `order_key`."""
    states: dict[str, ActionState] = {}
    for row in rows:
        state = states.setdefault(row["ref"], ActionState())
        if state.erased:
            continue
        state.events.append((row["id"], row["at"], row["action"]))
        if row["action"] == "erase":
            state.erased = True
    for state in states.values():
        for register, event in winners(state.events).items():
            if register == "visible":
                state.visible = event[2] == "unforget"
            else:
                state.person_done = event[2] == "done"
    return states


def action_states(db: sqlite3.Connection) -> dict[str, ActionState]:
    """Reduce the actions to each ID's state. This is the one place that reads them; every reader
    asks it.
    """
    return reduce_rows(db.execute("SELECT id, ref, at, action FROM actions ORDER BY id"))


def note_identity(row: sqlite3.Row | dict) -> tuple:
    """Say what makes two copies of a note the same record. Erased text is blank in every copy, so
    it cannot differ.
    """
    return (
        row["event_ref"],
        row["position"],
        row["type"],
        row["target"],
        row["project"],
        row["named"],
        row["text"],
    )


def note_hash(row: sqlite3.Row) -> str:
    return hashlib.sha1(repr(note_identity(row)).encode()).hexdigest()


def event_hash(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()

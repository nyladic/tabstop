"""Persist settled turn evidence and note mappings and ordered note attribution."""

import os

from tabstop.ingest.evidence import Batch

from . import attribution, privacy, resolution
from .ingest import place


def previous_turn(db, session: str, start: int) -> tuple[int | None, bool]:
    """The last turn this reader captured before `start`, and whether it had ended. Never one of
    migrated history, for which no mapping is invented."""
    row = db.execute(
        "SELECT turn, state FROM attribution_turns WHERE session = ? AND turn < ? "
        "ORDER BY turn DESC LIMIT 1",
        (session, start),
    ).fetchone()
    return (row["turn"], row["state"] == "settled") if row else (None, False)


def new_events(db, session: str, events) -> set[str]:
    """Identify new messages before the writer inserts them, in the same transaction."""
    return {
        event.ref
        for event in events
        if db.execute(
            "SELECT 1 FROM event_rows WHERE session = ? AND ref = ?", (session, event.ref)
        ).fetchone()
        is None
    }


def places(db, session: str, turn: int) -> set[str]:
    """The projects a turn is known to have worked in."""
    return {
        row["project"]
        for row in db.execute(
            "SELECT DISTINCT project FROM turn_evidence WHERE session = ? AND turn = ?",
            (session, turn),
        )
    }


def store(
    db, session: str, source: str, batch: Batch, events, folder: str, fresh: set[str]
) -> None:
    """Called inside the note writer's transaction, with current destination authorization."""
    start_project = resolution.start_project(db, folder)
    for ident, byte in batch.private_lines().items():  # not read, so not placed by their reader
        place(db, session, ident, byte)
    for begin, end in batch.loose:
        privacy.drop(db, session, begin, end)
    for turn in batch.turns:
        if turn.private:
            privacy.suppress(db, session, turn.byte, turn.end, start_project)
            continue
        held = db.execute(
            "SELECT state FROM attribution_turns WHERE session = ? AND turn = ?",
            (session, turn.byte),
        ).fetchone()
        was = held["state"] if held else ""
        db.execute(
            "INSERT INTO attribution_turns VALUES (?, ?, ?, ?) "
            "ON CONFLICT (session, turn) DO UPDATE SET state = excluded.state",
            (
                session,
                turn.byte,
                start_project,
                "pending" if turn.open and was != "settled" else "settled",
            ),
        )
        known = places(db, session, turn.byte)
        for operand in turn.operands:
            kind = operand.kind
            if operand.command and not turn.outcomes.get(operand.call):
                continue
            if kind == "attempted_change" and turn.outcomes.get(operand.call):
                kind = "successful_change"
            if kind == "command_path" and os.path.isdir(operand.path):
                kind = "command_cwd"
            resolved = resolution.remember_evidence(
                db, session, turn.byte, operand.key(source), kind, operand.path
            )
            batch.unresolved += resolved is None
        # new evidence files the turn's notes again, from all that is known of the turn now
        again = (
            {
                row["event_ref"]
                for row in db.execute(
                    "SELECT event_ref FROM note_turns WHERE session = ? AND turn = ?",
                    (session, turn.byte),
                )
            }
            if was and places(db, session, turn.byte) != known
            else set()
        )
        for event_ref in sorted(again - fresh):
            attribution.settle(db, session, event_ref, turn.byte, start_project)
        for event in events:
            if not turn.byte <= event.byte < turn.end:
                continue
            # a transcript read again only says where its turns are now, and a note from before
            # 0.6 gets no turn
            db.execute(
                "INSERT OR IGNORE INTO note_turns "
                "SELECT n.session, n.event_ref, n.position, ? FROM note_rows n "
                "JOIN note_attribution a USING (session, event_ref, position) "
                "WHERE n.session = ? AND n.event_ref = ? AND (? OR a.state != 'legacy')",
                (turn.byte, session, event.ref, event.ref in fresh),
            )
            if event.ref in fresh:
                attribution.settle(db, session, event.ref, turn.byte, start_project)
    attribution.settle_known(db)

"""Acknowledging what a hook delivered."""

import sqlite3

from tabstop.hooks import guard
from tabstop.store import meta


def acknowledge(db, session: str, delivery) -> None:
    """Run the delivery's emit step, record it as delivered, and commit it only if it was."""
    if delivery.on_emit:
        delivery.on_emit()
    ok = True
    if session:
        try:
            ok = meta.deliver(db, session, delivery.top, delivery.rebuild_generation)
        except sqlite3.Error:
            ok = False  # the text stands; nothing is recorded as delivered
            guard.record_hook_failure("delivery")  # so a repeating note leaves a trace
    if ok and delivery.commit:
        delivery.commit()

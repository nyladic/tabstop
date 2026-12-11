"""Show what older notes would be filed under, and file them when the owner says so."""

import sqlite3

from tabstop.cli import emit
from tabstop.cli.output import fail_message, screen_width
from tabstop.core.view import view
from tabstop.core.viewtypes import View
from tabstop.render.text import printable, wrap_cells
from tabstop.store import attribution, connection, errors, replay

STATUSES = ("unchanged", "proposed", "missing", "excluded", "unresolved")
KEPT_OUT = "a project that is off"


def run(options) -> None:
    if options.attribution_action == "apply":
        apply(options.token)
        return
    db = connection.read_only()
    if db is None:
        fail_message("there is no store to look at", code=1)
    try:
        found, token = replay.preview(db)
        shown = lines(db, found)
    finally:
        db.close()
    for line in shown:
        tell(printable(line))
    if any(one.status in ("proposed", "unresolved") for one in found):
        emit.line("")
        tell(f"To make these changes, run tabstop attribution apply {token}", held=token)


def tell(line: str, held: str = "") -> None:
    for part in wrap_cells(line, screen_width(), held):
        emit.line(part)


def lines(db: sqlite3.Connection, found: list) -> list[str]:
    """One line for each note, then the counts."""
    from datetime import datetime, timezone

    seen = view(db, datetime.now(timezone.utc))
    out = []
    for one in found:
        now = [project for project, _ in attribution.associations(db, one.key)[1]]
        line = f"{one.ref}  {names(seen, now)}"
        if one.status == "proposed":
            line += f" -> {names(seen, one.projects)}, by {replay.WHY[one.provenance]}"
            if len(one.projects) > 1:
                line += ", cross-project"
        elif one.status == "unresolved":
            line += f" -> no project, {one.reason}"
        else:
            line += f"  stays, {one.reason}"
        out.append(line)
    counts = [f"{sum(o.status == status for o in found)} {status}" for status in STATUSES]
    return [*out, ", ".join(counts)]


def names(seen: View, ids: list[str]) -> str:
    if not ids:
        return "no project"
    return ", ".join(sorted({seen.names.get(one, KEPT_OUT) for one in ids}))


def apply(token: str) -> None:
    db = connection.connect()
    try:
        changed, refused = errors.attempt(replay.apply, db, token)
    finally:
        db.close()
    if refused:
        fail_message(refused, code=1)
    emit.line(f"Filed {changed} note{'s' if changed != 1 else ''} again.")

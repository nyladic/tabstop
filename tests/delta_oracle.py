"""The reference forms of the prompt text, kept out of the package because no command runs them.

`_changes` builds the text from the all-purpose view; `_changes_fast` and `changes_since_last_turn`
are the older entry points the prompt hook used before it read through `read_surface`. Tests
compare the live path (`read_surface` and `prompt_delta`) against them. Every other name is the
live `tabstop.render.delta` module's, so `E.render_delta` is this module in the current layout.
"""

import sqlite3
from datetime import datetime

from tabstop.core.projects import ensure_allowed
from tabstop.core.view import resolve, view
from tabstop.render import delta as _live
from tabstop.render.delta import HEADER, delta_text, reply_boundary, source_problem_lines
from tabstop.store.meta import deliver
from tabstop.store.scope import scope_folders

# The snapshot being rendered by changes_since_last_turn, so _changes_fast joins it instead of
# reading and authorizing again.
_rendering: list = []


def __getattr__(name):
    return getattr(_live, name)


def changes_since_last_turn(
    db: sqlite3.Connection, project: str, session: str, began: str, now: datetime, also: tuple = ()
) -> str:
    """Say what is new since this session's last delivery, then acknowledge it."""
    from tabstop.core import readctx, readdelta, readtypes

    names = tuple({name for name in (session, *also) if name})

    def render(ctx):
        cursor = readdelta.delta_cursor(ctx, began)
        _rendering[:] = [ctx]
        try:
            text = _changes_fast(ctx.db, project, session, began, now, cursor, ctx.snapshot.top)
        finally:
            _rendering.clear()
        from tabstop.render.delta import event_problem_lines

        lines = event_problem_lines(ctx.db, session, cursor, ctx.snapshot.top)
        lines += source_problem_lines(ctx.db, names, cursor, ctx.snapshot.top, authorized=True)
        if lines:
            head = "" if text else HEADER
            text = "\n".join(part for part in (text, head, *lines) if part)
        return readtypes.Rendered(text)

    delivery = readctx.read_surface(db, render, session=session)
    if delivery is None:  # a rebuild is under way, or authorization changed twice
        return ""
    if session:
        deliver(db, session, delivery.top, delivery.rebuild_generation)
    return delivery.text


def _changes_fast(
    db: sqlite3.Connection,
    project: str,
    session: str,
    began: str,
    now: datetime,
    cursor: int,
    top: int,
) -> str:
    """Give the prompt text for the window (cursor, top], read from the snapshot being rendered."""
    from tabstop.core import readctx
    from tabstop.core import readdelta as core_readdelta

    if _rendering and _rendering[0].db is db:
        return core_readdelta.delta(_rendering[0], project, session, began, cursor, top)
    ctx = readctx.ReadContext(db, session=session, own_transaction=False, now=now)
    try:
        return core_readdelta.delta(ctx, project, session, began, cursor, top)
    finally:
        ctx.close()


def _changes(
    db: sqlite3.Connection,
    project: str,
    session: str,
    began: str,
    now: datetime,
    cursor: int,
    top: int,
) -> str:
    """Give the prompt text from the all-purpose view."""
    scope = scope_folders(db)
    ensure_allowed(db, scope)
    boundary = reply_boundary(db, session, began)
    if boundary is None:
        return ""
    seen = view(db, now)
    project = resolve(db, seen, project)[0]
    turn = boundary[2]
    unnoted = turn is not None and any(
        who == session and number == turn and owner == project
        for who, number, owner, _ in seen.unnoted
    )
    actions = db.execute(
        "SELECT ref, action FROM actions WHERE seq > ? AND seq <= ? ORDER BY id", (cursor, top)
    ).fetchall()
    return delta_text(project, session, seen.statuses, seen.findings, unnoted, actions, cursor, top)

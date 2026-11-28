"""One read snapshot for every surface: the interface every read goes through.

`ReadContext` reads one transaction's worth of state (generations, scope, top, cursor, the allowed
folders) and answers `gather` / `reduce` from it; `read_surface` and `guarded_preview` render under
it and recheck the user-command generations before anything is emitted. `on_render` is the test
seam.
"""

import contextlib
import sqlite3
from collections.abc import Callable, Sequence
from datetime import datetime, timezone

from tabstop.core import projects as project_rules
from tabstop.core.projects import Facts, authorize_init
from tabstop.core.projects import authorize_folders as _authorize_folders
from tabstop.core.readgather import GatherMixin
from tabstop.core.readreduce import ReduceMixin
from tabstop.core.readtypes import (
    Delivery,
    Meta,
    Rendered,
    Snapshot,
)
from tabstop.store import meta as store_meta
from tabstop.store import scope as store_scope
from tabstop.store import transactions

# TEST SEAM: tests assign a callable; read_surface and guarded_preview call on_render("rendered")
# between render and the generation recheck, the report protocol calls on_render("modelled") between
# the model calls and persistence, and on_render("persist_guard") once per item after its
# dependency-evidence guard passes, inside the persistence transaction. None in production.
on_render: Callable[[str], None] | None = None


def seam(stage: str) -> None:
    """Call the test seam if a test installed one."""
    if on_render is not None:
        on_render(stage)


class ReadContext(GatherMixin, ReduceMixin):
    """One read snapshot.

    Hooks and every surface read through it: the generations, scope, ignores, `top`, the session
    cursor and the allowed folders are read first, in one read transaction; `gather` and `reduce`
    answer from it.
    """

    def __init__(
        self,
        db: sqlite3.Connection,
        *,
        session: str = "",
        own_transaction: bool = True,
        now: datetime | None = None,
    ):
        own_transaction = (
            own_transaction and not db.in_transaction
        )  # inside a transaction the caller began, this joins it
        self.db, self.session, self.own = db, session, own_transaction
        self.now = now or datetime.now(timezone.utc)
        self._meta: Meta | None = None
        # Filesystem facts shared by authorization and the project table; dropped at close.
        self.facts: Facts | None = Facts()
        self._refresh = False
        self._open = True
        if own_transaction:
            db.execute("BEGIN")
        try:
            rebuild = store_meta.meta_value(db, "rebuild_generation") or 0
            rebuilding = store_meta.meta_value(db, "rebuilding") == 1
            scope_generation = store_meta.meta_value(db, "scope_generation") or 0
            ignore_generation = store_meta.meta_value(db, "ignore_generation") or 0
            scope, ignored = (
                tuple(store_scope.scope_folders(db)),
                tuple(store_scope.ignored_paths(db)),
            )
            top = store_meta.max_seq(db)
            self.cursor = store_meta.delivered_to(db, session) if session else None
            self.snapshot = Snapshot(
                rebuild, rebuilding, scope_generation, ignore_generation, top, scope, ignored
            )
            self.allowed: frozenset = frozenset()
            if rebuilding:
                # The tables hold exactly this snapshot's decision: nothing is admitted, whatever an
                # earlier build left behind.
                project_rules.load_temp(
                    db, "allowed_folders", "SELECT value AS cwd FROM json_each(?)", [], "cwd"
                )
                project_rules.load_temp(
                    db,
                    "allowed_init",
                    "SELECT json_extract(value, '$[0]') AS project, json_extract(value, '$[1]') "
                    "AS named FROM json_each(?)",
                    [],
                    "project, named",
                )
            else:
                self.allowed = project_rules.authorize_folders(
                    db, scope, self.facts
                )  # by attribute, so one fresh build per snapshot is observable
                authorize_init(
                    db, scope, self.allowed, self.facts
                )  # this context's own facts, passed explicitly
            project_rules.register_snapshot(
                db, self
            )  # from here to close() the tables above are the only membership
        except BaseException:
            self.close(rollback=True)
            raise

    @property
    def meta(self) -> Meta:
        if self._meta is None:
            self._meta = Meta(self)
        return self._meta

    def close(self, rollback: bool = False) -> None:
        """Commit the read transaction when this context began it.

        A caller-owned context never issues transaction control.
        """
        project_rules.release_snapshot(self.db, self)
        # Meta points back at this context: let go of it, so a closed context is freed by reference
        # counting, not by the collector.
        self._meta = None
        if self._open and self.own:
            self._open = False
            with contextlib.suppress(sqlite3.Error):
                self.db.execute("ROLLBACK" if rollback else "COMMIT")
        self._open = False
        self.facts = None


def fresh_generations(db) -> tuple[int, int] | None:
    """Read scope_generation and ignore_generation on a FRESH connection (so a transaction this one
    holds cannot hide a change).
    """
    row = db.execute("PRAGMA database_list").fetchone()
    path = row[2] if row else ""
    if not path:
        return store_meta.meta_value(db, "scope_generation") or 0, store_meta.meta_value(
            db, "ignore_generation"
        ) or 0
    other = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        other.row_factory = sqlite3.Row
        return store_meta.meta_value(other, "scope_generation") or 0, store_meta.meta_value(
            other, "ignore_generation"
        ) or 0
    finally:
        other.close()


def read_surface(
    db,
    render: Callable[[ReadContext], Rendered],
    *,
    session: str = "",
    refused: Callable[[str], None] | None = None,
) -> Delivery | None:
    """BEGIN, snapshot, render, close; then recheck the two user-command generations on a fresh
    connection.

    Changed: render once more from a fresh snapshot; changed again: None. A snapshot that sees a
    rebuild under way: None. A None return is exactly None (tests assert it); `refused`, when given,
    is called with the reason, "rebuilding" or "revoked", so a caller can say the one fixed sentence
    only for the first.
    """
    for _ in (1, 2):
        ctx = ReadContext(db, session=session)
        try:
            if ctx.snapshot.rebuilding:
                if refused:
                    refused("rebuilding")
                return None
            rendered = render(ctx)
        finally:
            ctx.close()
        seam("rendered")
        snap = ctx.snapshot
        if fresh_generations(db) == (snap.scope_generation, snap.ignore_generation):
            return Delivery(
                rendered.text, snap.top, snap.rebuild_generation, rendered.on_emit, rendered.commit
            )
    if refused:
        refused("revoked")
    return None


def guarded_preview(db, build: Callable[[ReadContext], Rendered]) -> str | None:
    """Run a preview that writes and rolls back inside BEGIN IMMEDIATE, with a caller-owned context;
    after the lock is released, recheck the user-command generations like read_surface does.

    Changed: run the whole preview once more; changed again: None.
    """
    for _ in (1, 2):
        transactions.begin(db)
        try:
            ctx = ReadContext(db, own_transaction=False)
            try:
                # A preview never renders from a rebuild's partial rows: refuse first.
                if ctx.snapshot.rebuilding:
                    return None
                rendered = build(ctx)
            finally:
                ctx.close()
        finally:
            db.execute("ROLLBACK")
        seam("rendered")
        snap = ctx.snapshot
        if fresh_generations(db) == (snap.scope_generation, snap.ignore_generation):
            return rendered.text
    return None


def authorize_folders(db, scope: Sequence[str]) -> frozenset[str]:
    """Defined in core/projects.py (); re-exported here so the interface list is in one place."""
    return _authorize_folders(db, scope)

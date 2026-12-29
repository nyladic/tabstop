"""What is new for a session, and one project as a `View`, read through a snapshot."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tabstop.core import projects as project_rules
from tabstop.core.readtypes import Meta, Rendered, Seeds, Want
from tabstop.core.viewtypes import WORK_NOTES, View
from tabstop.store.states import note_identity

if TYPE_CHECKING:
    from tabstop.core.readctx import ReadContext


def unnoted_turn(ctx: ReadContext, session: str, turn: int, project: str) -> bool:
    closure = ctx.gather(Seeds(turn=(session, turn)))
    return bool(ctx.reduce(closure, Want(unnoted=(session, turn, project))).unnoted)


def resolve_project(meta: Meta, text: str) -> str:
    """Find the project a person named, from authorized projects only: its ID, its shown name, or a
    plain name only it holds.
    """
    text = text.lower()
    if text in meta.collisions:
        return ""
    if text in meta.roots:
        return text
    visible = {key: root for key, root in meta.roots.items() if key not in meta.collisions}
    exact = [key for key in visible if meta.names[key] == text]
    if exact:
        return exact[0]
    found = [key for key, root in visible.items() if project_rules.base_name(root) == text]
    return found[0] if len(found) == 1 else ""


def delta_cursor(ctx: ReadContext, began: str) -> int:
    """The session's delivery cursor from the snapshot; a session no hook has started begins at what
    AUTHORIZED rows held when it began, or at `top` when its start is unknown.
    """
    from tabstop.render import delta as render_delta

    if ctx.cursor is not None:
        return ctx.cursor
    if not began:
        return ctx.snapshot.top
    known = ctx.__dict__.setdefault(
        "_initial_cursors", {}
    )  # once per snapshot: the prompt build and the problem lines both ask
    if began not in known:
        known[began] = render_delta.initial_cursor(ctx.db, began)
    return known[began]


def prompt_delta(ctx: ReadContext, project: str, session: str, began: str) -> Rendered:
    """What is new for a session since its delivery cursor.

    Notes and the user's actions by sequence, both in (cursor, top].
    """
    return Rendered(delta(ctx, project, session, began, delta_cursor(ctx, began), ctx.snapshot.top))


def delta(ctx: ReadContext, project: str, session: str, began: str, cursor: int, top: int) -> str:
    """The prompt text for the window (cursor, top], read from the snapshot.

    Only the notes and actions in the window, their closure, and the last turn's unnoted check.
    """
    from tabstop.render import delta as render_delta

    db = ctx.db
    if ctx.snapshot.rebuilding:
        return ""
    boundary = render_delta.reply_boundary(db, session, began)
    if boundary is None:
        return ""
    reply_turn = boundary[2]
    project = resolve_project(ctx.meta, project)
    if project and render_delta.too_far_behind(db, cursor, top):
        return render_delta.far_text(project)
    closure = ctx.gather(Seeds(window=(cursor, top), actions_window=(cursor, top)))
    fresh_refs = frozenset(
        row["ref"] for row in closure.subjects if cursor < row["first_seq"] <= top
    )
    reduced = ctx.reduce(closure, Want(fresh_refs=fresh_refs))
    unnoted = bool(
        reply_turn is not None and project and unnoted_turn(ctx, session, reply_turn, project)
    )
    actions = db.execute(
        "SELECT ref, action FROM actions WHERE seq > ? AND seq <= ? ORDER BY id", (cursor, top)
    ).fetchall()
    from tabstop.hooks.guard import proof_line

    proof = proof_line(db, project, (cursor, top)) if project else ""
    return render_delta.delta_text(
        project, session, reduced.statuses, reduced.findings, unnoted, actions, cursor, top, proof
    )


def project_view(ctx: ReadContext, project: str) -> tuple[View, str]:
    """One project as a `View`, built from its closure instead of from every note in the store: its
    statuses with versions, its findings, its unnoted turns, and the replacement, closing and action
    state they rest on.

    Names and roots are the snapshot's authorized ones. Returns the view and the project's ID (empty
    when the name resolves to none).
    """
    project = resolve_project(ctx.meta, project)
    meta = ctx.meta
    if not project:
        return View(
            [], [], meta.names, meta.roots, set(meta.collisions), [], {}, {}, {}, frozenset()
        ), ""
    closure = ctx.gather(Seeds(project=project, with_ancestry=True))
    reduced = ctx.reduce(closure, Want(projects=frozenset({project}), versions=True))
    covered: set[tuple[str, int]] = set()
    kept = {
        item.ref: item
        for item in reduced.statuses
        if item.type in WORK_NOTES and item.status != "unresolved"
    }
    survivors = {row["ref"]: row for row in closure.subjects}
    for copy in closure.witnesses:
        row = survivors.get(copy["ref"])
        if row is not None and row["ref"] in kept and note_identity(copy) == note_identity(row):
            covered.add((copy["session"], copy["turn"]))
    unnoted = [
        (row["session"], row["turn"], row["project"], row["last"])
        for row in ctx.db.execute(
            "SELECT session, turn, project, MAX(at) AS last FROM work WHERE hidden = 0 AND "
            "project = ? AND cwd IN (SELECT cwd FROM allowed_folders) "
            "GROUP BY session, turn, project",
            (project,),
        )
        if (row["session"], row["turn"]) not in covered
    ]
    return View(
        reduced.statuses,
        reduced.findings,
        meta.names,
        meta.roots,
        set(meta.collisions),
        unnoted,
        reduced.replaced_by,
        reduced.closed,
        reduced.states,
        reduced.authorized,
    ), project

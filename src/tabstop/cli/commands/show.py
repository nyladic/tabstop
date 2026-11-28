"""Print the whole turn a message belongs to."""

from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.output import say, screen_width, show_json, styler
from tabstop.cli.snapshot import in_snapshot, in_view, visible_projects, who_of
from tabstop.core import textclean, viewtypes
from tabstop.core import view as views
from tabstop.render import grid
from tabstop.render import text as render_text
from tabstop.store import errors, refs, states


def show(db, ref: str, as_json: bool = False) -> None:
    in_snapshot(db, lambda: show_turn(db, ref, as_json))


def locate_turn(db, seen, ref: str, rows, allowed) -> tuple:
    """Return the message, its turn and its project's name, or refuse like an unknown ID."""
    from tabstop.core import history as past

    if rows is not None:
        row, turn = past.source_turn(db, ref, allowed)
        name = seen.names.get(next(note.project for note in seen.statuses if note.ref == ref), "-")
        return row, turn, name
    # a note ID the history refused is refused like an unknown one: its source turn is never a way
    # round
    row, turn = (
        (None, [])
        if db.execute("SELECT 1 FROM note_rows WHERE ref = ? LIMIT 1", (ref,)).fetchone()
        else refs.turn_rows(db, ref)
    )
    if row is None or not allowed(row):
        if (states.action_states(db).get(ref) or states.ActionState()).erased:
            raise errors.UnknownRef(f"{refs.short_ref(ref)} is erased, so there is nothing to show")
        short = f". An ID needs at least {refs.MIN_PREFIX} characters"
        raise errors.UnknownRef(
            f"No message has the ID {ref}{short if len(ref) < refs.MIN_PREFIX else ''}"
        )
    from tabstop.store.forgotten_lines import without_forgotten

    turn = [member for member in (turn or without_forgotten(db, [row])) if allowed(member)]
    return row, turn, seen.names.get(row["project"], "-")


def turn_json(db, ref: str, name: str, turn: list, session: str, rows) -> dict:
    from tabstop.ingest import codex

    first = next(
        (message for message in turn if message["who"] == "you"), turn[0] if turn else None
    )
    data = {
        "version": 1,
        "id": ref,
        "short_id": refs.short_ref(ref),
        "project": name,
        "at": (first["at"] or None) if first else None,
        "session": session or None,
        "resume": (codex.resume_hint(db, session) or None) if session else None,
        "messages": [
            {
                "id": m["ref"],
                "short_id": refs.short_ref(m["ref"]),
                "who": who_of(m),
                "from_init": m["ref"].startswith("init-"),
                "text": textclean.clean(m["text"], "FULL"),
            }
            for m in turn
            if m["text"]
        ],
    }
    return data if rows is None else {**data, "history": rows}


SPEAKERS = {"you": "asked", "ai": "answered", "script": "script"}


def turn_text(db, ref: str, name: str, turn: list, session: str, rows, now: datetime) -> str:
    from tabstop.core import history as past
    from tabstop.ingest import codex

    first = next(
        (message for message in turn if message["who"] == "you"), turn[0] if turn else None
    )
    style, width = styler(emit.stdout()), screen_width()
    moment = viewtypes.parse_time(first["at"]) if first else None
    when = (
        f"{render_text.day_word(first['at'], now.astimezone().date())} "
        f"{moment.astimezone().strftime('%H:%M')}"
        if moment and first
        else (first["at"][:16] if first else "")
    )
    lay = grid.Grid(width, 0, style)
    items = []
    if rows is not None:
        items += past.history_items(rows, now.astimezone().date())
        if turn:
            items.append(
                ("source", f"the turn that wrote {render_text.printable(refs.short_ref(ref))}")
            )
    for message in turn:
        if not message["text"]:  # every line of it was a forgotten note
            continue
        label = SPEAKERS[who_of(message)]
        label = "answered" if label == "answered" and session.startswith("codex:") else label
        full = textclean.clean(message["text"], "FULL")
        lines = full.split("\n")  # blank lines and indentation stay, as the message had them
        items += [("" if number else label, line) for number, line in enumerate(lines or [""])]
    closing = []
    if session:
        # the command on a line of its own, whole and with nothing after it, so it copies and runs
        closing = ["To resume it, run this command.", "  " + codex.resume_hint(db, session)]
    top = grid.title("show", [render_text.printable(name), when], width, style)
    return "\n".join(grid.blocks(top, lay.block("", items), closing))


def show_turn(db, ref: str, as_json: bool = False) -> None:
    """Print the whole turn a message belongs to, then how to resume it.

    For a note's ID, its history comes first.
    """
    from tabstop.core import history as past

    now = datetime.now(timezone.utc)
    seen = views.view(db, now)
    shown_projects = visible_projects(db, seen)
    ref = refs.resolve_ref(db, ref)

    def allowed(member):  # each member is authorized alone
        return in_view(db, member, shown_projects)

    if refs.authorized_notes(db, ref) and not any(note.ref == ref for note in seen.statuses):
        raise errors.UnknownRef(f"No message has the ID {ref}")  # a retired note type
    if past.gone(seen, ref) and any(
        note.ref == ref and note.project in shown_projects for note in seen.statuses
    ):  # a note of a folder turned off or ignored is refused as unknown, saying nothing of it
        word = "erased" if seen.states[ref].erased else "forgotten"
        raise errors.UnknownRef(
            f"{render_text.printable(refs.short_ref(ref))} is {word}, so there is nothing to show"
        )
    rows = past.history(seen, ref)
    row, turn, name = locate_turn(db, seen, ref, rows, allowed)
    session = row["session"] if row is not None else ""
    if as_json:
        show_json(turn_json(db, ref, name, turn, session, rows))
        return
    say(turn_text(db, ref, name, turn, session, rows, now))

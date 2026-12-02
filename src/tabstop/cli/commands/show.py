"""Print the whole turn a message belongs to."""

from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.output import prose_width, show_json, styler
from tabstop.cli.snapshot import in_snapshot, in_view, visible_projects, who_of
from tabstop.core import textclean, viewtypes
from tabstop.core import view as views
from tabstop.render import text as render_text
from tabstop.render.prose import Doc, Fact, Point, with_stop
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


SPEAKERS = {"you": "You asked", "ai": "Claude answered", "script": "Script"}
NOTE_TYPES = {"state": "stopped", "decided": "decided", "rule": "rule"}


def clock_of(moment: str, today) -> str:
    """A time as "today 09:36", on the 24-hour clock."""
    found = viewtypes.parse_time(moment)
    if not found:
        return moment[:16]
    return f"{render_text.day_word(moment, today)} {found.astimezone().strftime('%H:%M')}"


def as_written(line: str, width: int) -> list[str]:
    """A line of a message as it was written. One that is too wide wraps under its own indent."""
    if render_text.cells(line) <= width:
        return [line]
    indent = line[: len(line) - len(line.lstrip())]
    room = max(width - len(indent), 10)
    return [indent + part for part in render_text.wrap_cells(line, room)]


def turn_text(db, ref: str, name: str, turn: list, session: str, rows, now: datetime) -> str:
    from tabstop.ingest import codex

    first = next(
        (message for message in turn if message["who"] == "you"), turn[0] if turn else None
    )
    today = now.astimezone().date()
    doc = Doc(prose_width(), styler(emit.stdout()))
    shown_name = render_text.printable(name)
    written = f"{clock_of(first['at'], today)} in {shown_name}" if first else shown_name
    asked = next((row for row in rows or [] if row["requested"]), None)
    if asked:
        when = clock_of(asked["at"], today) if asked["at"] else ""
        current = "yes" if asked["status"] == "standing" else "no"
        doc.header(
            f"Note {render_text.printable(refs.short_ref(ref))}",
            [
                Fact("type", NOTE_TYPES.get(asked["type"], render_text.printable(asked["type"]))),
                Fact("written", f"{when} in {shown_name}" if when else written),
                Fact("current", current),
            ],
        )
        if asked["text"]:
            doc.paragraph(with_stop(render_text.printable(asked["text"])))
    else:
        doc.header(
            f"Message {render_text.printable(refs.short_ref(ref))}", [Fact("written", written)]
        )
    if rows and (len(rows) > 1 or any(happened(row) for row in rows)):
        doc.section("History", [history_point(row, today) for row in rows])
    heads: dict[str, list[str]] = {}
    for message in turn:
        if not message["text"]:  # every line of it was a forgotten note
            continue
        label = SPEAKERS[who_of(message)]
        label = (
            "Codex answered"
            if label == "Claude answered" and session.startswith("codex:")
            else label
        )
        full = textclean.clean(message["text"], "FULL")
        for line in full.split("\n"):  # blank lines and indentation stay, as the message had them
            heads.setdefault(label, []).extend(as_written(line, doc.width))
    for label, lines in heads.items():
        doc.add([doc.style("section", label), *lines])
    if session:
        # the command on a line of its own, whole, so it copies and runs
        doc.hint("To open that session again, run this.", command=codex.resume_hint(db, session))
    return doc.render()


def happened(row: dict) -> list[dict]:
    """What happened to a note after it was written, other than a replacement written later."""
    return [one for one in row["actions"] if one["action"] != "written"]


def history_point(row: dict, today) -> Point:
    """One version of a note in its history, with the day and ID, and whether it is out of date."""
    text = with_stop(render_text.printable(row["text"])) if row["text"] else ""
    old = "" if row["status"] == "standing" else " \u00b7 out of date"
    point = Point(
        text, tail=f"{render_text.day_word(row['at'], today)}{old} \u00b7 {row['id']}"
    )
    if row["replaces"]:
        point.facts.append(
            Fact("replaces", ", ".join(render_text.printable(one) for one in row["replaces"]))
        )
    for one in happened(row):
        said = f"{render_text.printable(one['action'])} {render_text.day_word(one['at'], today)}"
        point.facts.append(Fact("then", said))
    return point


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
    emit.line(turn_text(db, ref, name, turn, session, rows, now))

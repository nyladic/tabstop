"""One note's history: the notes joined to it by accepted replacements, and what happened to each.

It reads only the view's own validated references and only notes the view calls authorized, so it
can show nothing a status screen could not.
"""

from datetime import datetime, timezone

from tabstop.core.viewtypes import View, parse_time
from tabstop.render import phrase
from tabstop.render.text import day_word, local_day, note_text, printable

EARLIEST = datetime.min.replace(tzinfo=timezone.utc)
PERSON_WORDS = {
    "forget": "forgotten",
    "unforget": "brought back",
}


def gone(seen: View, ref: str) -> bool:
    """Whether the person forgot or erased this note, which no output may then show."""
    state = seen.states.get(ref)
    return bool(state and (state.erased or not state.visible))


def component(seen: View, ref: str, known: set[str]) -> set[str]:
    """Every authorized note joined to this one by accepted replacements, in either direction.

    A walk that meets a note twice stops there.
    """
    joined: dict[str, set[str]] = {}
    for target, replacers in seen.replaced_by.items():
        for replacer in replacers:
            if target in known and replacer in known:
                joined.setdefault(target, set()).add(replacer)
                joined.setdefault(replacer, set()).add(target)
    found, queue = {ref}, [ref]
    while queue:
        for other in joined.get(queue.pop(), ()):
            if other not in found:
                found.add(other)
                queue.append(other)
    return found


def history(seen: View, ref: str) -> list[dict] | None:
    """The requested note's history, oldest first, or None when the ID is not an authorized note.

    Each row names what it replaces and what replaced it, and lists what happened to it in time
    order, apart from its current status.
    """
    if ref not in seen.authorized or gone(seen, ref):
        return None
    # A forgotten or erased note is no member, so it is never listed and it cuts the chain there.
    by_ref = {
        note.ref: note
        for note in seen.statuses
        if note.ref in seen.authorized and not gone(seen, note.ref)
    }
    members = component(seen, ref, set(by_ref))

    def stamp(note):
        return parse_time(note.at) or EARLIEST

    rows = []
    for note in sorted((by_ref[one] for one in members), key=lambda note: (stamp(note), note.ref)):
        replacers = sorted(
            (one for one in seen.replaced_by.get(note.ref, []) if one in members),
            key=lambda one: (stamp(by_ref[one]), one),
        )
        earlier = sorted(
            target
            for target, found in seen.replaced_by.items()
            if note.ref in found and target in members
        )
        happened = [("written", note.at)]
        happened += [(f"replaced by {one}", by_ref[one].at) for one in replacers]
        state = seen.states.get(note.ref)
        happened += [
            (PERSON_WORDS[action], at)
            for _, at, action in (state.events if state else [])
            if action in PERSON_WORDS
        ]
        happened.sort(
            key=lambda item: parse_time(item[1]) or EARLIEST
        )  # stable: equal times keep the order they were gathered in
        rows.append(
            {
                "id": note.ref,
                "type": note.type,
                "text": note_text(note.text, note.session),
                "day": local_day(note.at),
                "at": note.at,
                "status": note.status,
                "version": note.version,
                "requested": note.ref == ref,
                "replaces": earlier,
                "replaced_by": replacers,
                "actions": [{"action": action, "at": at} for action, at in happened],
            }
        )
    return rows


def source_turn(db, ref: str, allowed) -> tuple:
    """The message a note was written in and every typed, script or reply message of its turn, using
    only copies `allowed` accepts.

    A note kept by two sessions is read from the one that is in scope, never from the other.
    """
    candidates = db.execute(
        "SELECT e.* FROM notes n JOIN events e ON e.session = n.session AND e.ref = n.event_ref "
        "WHERE n.ref = ? AND e.text != '' ORDER BY e.session",
        (ref,),
    ).fetchall()
    row = next((one for one in candidates if allowed(one)), None)
    if row is None:
        return None, []
    turn = db.execute(
        "SELECT * FROM events WHERE session = ? AND turn = ? "
        "AND how IN ('typed', 'script', 'reply') AND text != '' ORDER BY byte, id",
        (row["session"], row["turn"]),
    ).fetchall()
    from tabstop.store.forgotten_lines import without_forgotten

    return row, without_forgotten(db, [member for member in (turn or [row]) if allowed(member)])


STATUS_WORDS = {"standing": "still current"}  # what a status means, where its name says it poorly


def history_items(rows: list[dict], today) -> list[tuple]:
    """The history rows: each version's text with its ID and day, then what happened to it."""
    items: list[tuple] = []
    for row in rows:
        text = printable(row["text"]) or phrase.aside(phrase.word(row["type"]))
        items.append(("" if items else "history", text, row["id"], day_word(row["at"], today)))
        status = STATUS_WORDS.get(row["status"], row["status"])
        if row["requested"] and len(rows) > 1:
            status += " (the one you asked for)"
        items.append(("", status))
        if row["replaces"]:
            items.append(("", "replaces " + ", ".join(printable(one) for one in row["replaces"])))
        for action in row["actions"]:
            items.append(("", f"{printable(action['action'])} {day_word(action['at'], today)}"))
    return items

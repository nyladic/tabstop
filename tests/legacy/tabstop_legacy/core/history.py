"""One note's history: the notes joined to it by accepted replacements, and what happened to each. It reads only the view's own
validated references and only notes the view calls authorized, so it can show nothing a status screen could not."""

from datetime import datetime, timezone

from tabstop_legacy.render.output import Row, at_stop, local_day, meta_of, printable, shown, short_day
from tabstop_legacy.core.view import View, parse_time

EARLIEST = datetime.min.replace(tzinfo=timezone.utc)
PERSON_WORDS = {"forget": "forgotten", "unforget": "brought back", "done": "closed by you", "reopen": "reopened"}


def component(seen: View, ref: str, known: set[str]) -> set[str]:
    """Every authorized note joined to this one by accepted replacements, in either direction. A walk that meets a note twice stops there."""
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
    """The requested note's history, oldest first, or None when the ID is not an authorized note. Each row names what it replaces and what
    replaced it, and lists what happened to it in time order, apart from its current status."""
    if ref not in seen.authorized:
        return None
    by_ref = {note.ref: note for note in seen.statuses if note.ref in seen.authorized}
    members = component(seen, ref, set(by_ref))
    stamp = lambda note: parse_time(note.at) or EARLIEST
    rows = []
    for note in sorted((by_ref[one] for one in members), key=lambda note: (stamp(note), note.ref)):
        replacers = sorted((one for one in seen.replaced_by.get(note.ref, []) if one in members), key=lambda one: (stamp(by_ref[one]), one))
        closers = sorted((one for one in seen.closed_by.get(note.ref, []) if one in by_ref), key=lambda one: (stamp(by_ref[one]), one))
        earlier = sorted(target for target, found in seen.replaced_by.items() if note.ref in found and target in members)
        happened = [("written", note.at)]
        happened += [(f"replaced by {one}", by_ref[one].at) for one in replacers]
        happened += [(f"closed by {one}", by_ref[one].at) for one in closers]
        state = seen.states.get(note.ref)
        happened += [(PERSON_WORDS[action], at) for _, at, action in (state.events if state else []) if action in PERSON_WORDS]
        happened.sort(key=lambda item: parse_time(item[1]) or EARLIEST)  # stable: equal times keep the order they were gathered in
        rows.append({"id": note.ref, "type": note.type, "text": shown(note.text), "day": local_day(note.at), "at": note.at, "status": note.status,
                     "version": note.version, "requested": note.ref == ref, "replaces": earlier, "replaced_by": replacers,
                     "actions": [{"action": action, "at": at} for action, at in happened]})
    return rows


def source_turn(db, ref: str, allowed) -> tuple:
    """The message a note was written in and every typed, script or reply message of its turn, using only copies `allowed` accepts.
    A note kept by two sessions is read from the one that is in scope, never from the other."""
    candidates = db.execute("SELECT e.* FROM notes n JOIN events e ON e.session = n.session AND e.ref = n.event_ref "
                            "WHERE n.ref = ? AND e.text != '' ORDER BY e.session", (ref,)).fetchall()
    row = next((one for one in candidates if allowed(one)), None)
    if row is None:
        return None, []
    turn = db.execute("SELECT * FROM events WHERE session = ? AND turn = ? AND how IN ('typed', 'script', 'reply') AND text != '' ORDER BY byte, id",
                      (row["session"], row["turn"])).fetchall()
    return row, [member for member in (turn or [row]) if allowed(member)]


def history_lines(rows: list[dict], today, width, style) -> list[str]:
    """The History section at the tab stops: each version's text with its ID, day and status at the right, then what happened to it."""
    items = []
    for row in rows:
        items.append(Row(printable(row["text"]) or f"({printable(row['type'])})", meta_of(row["id"], short_day(row["at"], today), row["status"],
                                                                                              "this one" if row["requested"] else "")))
        if row["replaces"]:
            items.append(Row("replaces " + ", ".join(printable(one) for one in row["replaces"]), kind="dim"))
        for action in row["actions"]:
            items.append(Row(f"{printable(action['action'])}  {short_day(action['at'], today)}", kind="dim"))
    return at_stop("History", items, width, style)

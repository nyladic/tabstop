"""The person's done and reopen: close an open item yourself, and undo only that."""

from datetime import datetime

from tabstop_legacy.store.db import ActionState, UnknownRef, check_ref, record_action, short_ref
from tabstop_legacy.core.view import view


def refuse(problem: str, next_step: str = "Nothing was changed. See what is open: tabstop pending") -> UnknownRef:
    error = UnknownRef(problem)
    error.next_step = next_step
    return error


def listed(refs: list[str]) -> str:
    shown = [short_ref(one) for one in sorted(refs)]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


def target(db, ref: str, now: datetime, verb: str = "closed"):
    """The one authorized open note an ID names, and the view it came from; anything else is refused before a row is written.
    A replaced note names its replacers: the action belongs on the newer one, and is never followed silently."""
    check_ref(db, ref, "done")  # unknown, erased, a message, or an ID two different notes share
    seen = view(db, now)
    note = next((one for one in seen.statuses if one.ref == ref and ref in seen.authorized), None)
    if note is None:
        raise refuse(f"no note or message has the id {ref}")
    if note.status == "replaced":
        replacers = [one for one in seen.replaced_by.get(ref, []) if one in seen.authorized]
        which = "that one" if len(replacers) == 1 else "one of them"
        raise refuse(f"{short_ref(ref)} was replaced by {listed(replacers)}; run it on {which}")
    if note.type != "open":
        raise refuse(f"{short_ref(ref)} is a {note.type} note, and only open items can be {verb}", "Nothing was changed. To remove a wrong note: tabstop forget " + short_ref(ref))
    return note, seen


def close_item(db, ref: str, now: datetime) -> bool:
    """Close an open item as the person, dated now. False when the person had already closed it."""
    note, seen = target(db, ref, now)
    if note.status == "forgotten":
        raise refuse(f"{short_ref(ref)} is forgotten", f"Nothing was changed. Bring it back first: tabstop unforget {short_ref(ref)}")
    if note.status == "unresolved":
        raise refuse(f"{short_ref(ref)} belongs to a project Tabstop cannot tell")
    if note.status == "done" and (seen.states.get(ref) or ActionState()).person_done:
        return False
    if note.status == "done":
        raise refuse(f"{short_ref(ref)} is already done")
    return record_action(db, ref, "done", now)


def reopen_item(db, ref: str, now: datetime) -> bool:
    """Undo the person's own close of an item. An item a later note closed stays closed. False when there is nothing of the person's to undo."""
    note, seen = target(db, ref, now, "reopened")
    if not (seen.states.get(ref) or ActionState()).person_done:
        if note.status == "standing":
            return False  # nothing of the person's is left to undo: a repeat is a confirmed no-op
        raise refuse(f"{short_ref(ref)} was not closed by you", "Nothing was changed. Only an item you closed with tabstop done can be reopened")
    return record_action(db, ref, "reopen", now)

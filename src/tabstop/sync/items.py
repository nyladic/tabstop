"""The item records a bundle carries, and the rules for making them from a store.

An item is a plain dict with a `kind`, a `key`, an `hlc` and an `origin`. The kinds and the field
names are a compatibility contract from the first bundle on (tests/fixtures holds the frozen one).
Text is cleaned once, here, at the sender: secrets masked, home paths made `~`, terminal controls
removed. What never leaves is everything not built below: message text, transcript offsets,
inodes, folders and paths, problem details, test commands, agent tasks."""

import hashlib
import os
import sys
from dataclasses import dataclass, field
from datetime import timezone

from tabstop.core import isotime, pathmatch, projects, secrets, textclean
from tabstop.store import refs, todos
from tabstop.store.attribution import MOVED, associations
from tabstop.store.states import action_states, erased_refs, winners
from tabstop.sync.device import Device

KEY_PREFIX = b"tabstop-sync/v1/note"
NOTE_TYPES = ("state", "decided", "open", "done", "rule")
KINDS = ("note", "action", "tombstone", "todo")


def note_key(event_ref: str, position: int) -> str:
    """The full, stable name of a note across machines. The nine character ID people see is only a
    display name and is never used to join records."""
    return hashlib.sha256(
        KEY_PREFIX + event_ref.encode() + b"\0" + str(position).encode()
    ).hexdigest()


FOLDER_TOKEN = "<tabstop:project-folder>"  # stands for the project's folder inside note text


def project_folders(root: str) -> list[str]:
    """Every folder registered for a project: its root and its linked worktrees, as typed and as
    resolved, longest first."""
    named = [root, *projects.worktrees(root)]  # a scope entry is its project's root already
    found = {os.path.normpath(one) for one in named if one} | {
        os.path.realpath(one) for one in named if one
    }
    return sorted((one for one in found if len(one) > 1), key=len, reverse=True)


def clean_text(text: str, folders=()) -> str:
    """Text as it may leave or enter: masked, the project's folders made one token, home paths
    removed, terminal controls removed. Cleaning twice changes nothing."""
    text = textclean.safe(text, lines=True)
    text = pathmatch.swap(text, folders, FOLDER_TOKEN, sys.platform == "darwin")
    return textclean.home(secrets.mask(text))


def expand_folder(text: str, folder: str) -> str:
    """The token turned into the folder this machine runs the project in."""
    if not folder:
        return text
    escaped = "".join(
        char if char.isascii() and (char.isalnum() or char in "-._~/") else _escaped(char)
        for char in folder
    )
    return text.replace("file://" + FOLDER_TOKEN, "file://" + escaped).replace(FOLDER_TOKEN, folder)


def _escaped(char: str) -> str:
    """One character as the `%XX` of its bytes, so a folder in a file link reads back whole."""
    return "".join(f"%{byte:02X}" for byte in char.encode("utf-8", "surrogatepass"))


def millis(moment: str) -> int:
    try:
        parsed = isotime.parse(moment)
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


@dataclass
class Collected:
    items: list = field(default_factory=list)
    notes: int = 0
    rules: int = 0
    erases: int = 0
    todos: int = 0
    actions: int = 0


def _origin(db, row, device: Device, peers: dict) -> dict:
    key = note_key(row["event_ref"], row["position"])
    if key in peers:
        return peers[key]
    session = row["session"]
    if session.startswith("add-"):
        return {"device": device.id, "tool": "manual", "session": ""}
    found = db.execute("SELECT tool FROM sources WHERE session = ? LIMIT 1", (session,)).fetchone()
    return {"device": device.id, "tool": found["tool"] if found else "unknown", "session": session}


def _peer_origins(db) -> dict:
    return {
        row["key"]: {
            "device": row["origin_device"],
            "tool": row["origin_tool"],
            "session": row["origin_session"],
        }
        for row in db.execute(
            "SELECT key, origin_device, origin_tool, origin_session FROM peer_notes"
        )
    }


# a note goes with every project it is filed under, and an older or erased one with the project it
# was written in
FILED_HERE = (
    "(EXISTS (SELECT 1 FROM note_projects p WHERE p.session = n.session "
    "AND p.event_ref = n.event_ref AND p.position = n.position AND p.project = ? "
    "AND p.provenance != 'legacy') OR (n.project = ? AND NOT EXISTS (SELECT 1 FROM "
    "note_attribution a WHERE a.session = n.session AND a.event_ref = n.event_ref "
    "AND a.position = n.position AND a.state != 'legacy')))"
)


def legacy(db, row) -> bool:
    """Whether the project a note names still decides where it is filed. The name of a note filed
    by attribution stays here, since it may name a project the receiver was not sent."""
    found = associations(db, (row["session"], row["event_ref"], row["position"]))
    return found[0] in ("", "legacy")


def collect(db, project: str, device: Device, folders=()) -> Collected:
    """Every item of one project that may leave this machine. Runs inside a read snapshot, so only
    notes whose message is in a folder Tabstop is on for are seen."""
    refs.authorize_all(db)
    states = action_states(db)
    erased = erased_refs(db)  # erased IDs and erased messages, held here or not
    peers = _peer_origins(db)
    rows = db.execute(
        "SELECT n.* FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = "
        f"n.event_ref WHERE {FILED_HERE} AND {refs.AUTHORIZED_NOTE} "
        "ORDER BY n.at, n.session, n.event_ref, n.position",
        (project, project),
    ).fetchall()
    chosen: dict = {}
    for row in rows:
        key = note_key(row["event_ref"], row["position"])
        if key not in chosen or (row["text"] and not chosen[key]["text"]):
            chosen[key] = row
    key_of = {row["ref"]: key for key, row in chosen.items()}
    out = Collected()
    for key, row in chosen.items():
        origin = _origin(db, row, device, peers)
        moment = millis(row["at"])
        if row["ref"] in erased or row["event_ref"] in erased:
            out.items.append(
                {
                    "kind": "tombstone",
                    "key": key,
                    "hlc": [moment, 0, device.id],
                    "origin": origin,
                    "ref": row["ref"],
                    "event_ref": row["event_ref"],
                    "position": row["position"],
                }
            )
            out.erases += 1
            continue
        out.items.append(
            {
                "kind": "note",
                "key": key,
                "hlc": [moment, 0, device.id],
                "origin": origin,
                "ref": row["ref"],
                "event_ref": row["event_ref"],
                "position": row["position"],
                "type": row["type"],
                "named": clean_text(row["named"], folders) if legacy(db, row) else "",
                "text": clean_text(row["text"], folders),
                "target": row["target"],
                "target_key": key_of.get(row["target"], ""),
                "at": row["at"],
            }
        )
        out.rules += row["type"] == "rule"
        out.notes += row["type"] != "rule"
        out.items += _actions(states.get(row["ref"]), key, row, device, origin, out)
    out.items += _forwarded_erases(db, project, device, {item["key"] for item in out.items}, out)
    out.items += _todos(db, project, device, out, folders)
    return out


def _forwarded_erases(db, project: str, device: Device, held: set, out: Collected) -> list:
    """The erases a bundle brought for notes this store never held, passed on as they came."""
    found = []
    for row in db.execute(
        "SELECT * FROM erased_notes WHERE project = ? AND key NOT LIKE ? ORDER BY hlc_ms, key",
        (project, MOVED + "%"),
    ):
        key = row["key"].split("#")[0]  # one this store erased is kept once for each project
        if key in held:
            continue
        found.append(
            {
                "kind": "tombstone",
                "key": key,
                "hlc": [row["hlc_ms"], 0, device.id],
                "origin": {
                    "device": row["origin_device"] or device.id,
                    "tool": row["origin_tool"],
                    "session": row["origin_session"],
                },
                "ref": row["ref"],
                "event_ref": row["event_ref"],
                "position": row["position"],
            }
        )
    out.erases += len(found)
    return found


def _actions(state, key: str, row, device: Device, origin: dict, out: Collected) -> list:
    """The winning action of each register, visibility (forget, unforget) and completion (done,
    reopen), by the one order `states.order_key`, so the receiver ranks it against its own."""
    if state is None:
        return []
    last = {name: (event[1], event[2]) for name, event in winners(state.events).items()}
    found = []
    for at, action in last.values():
        found.append(
            {
                "kind": "action",
                "key": key,
                "hlc": [millis(at), 0, device.id],
                "origin": origin,
                "ref": row["ref"],
                "action": action,
                "at": at,
            }
        )
    out.actions += len(found)
    return found


def _todos(db, project: str, device: Device, out: Collected, folders=()) -> list:
    peers = {
        row["id"]: row["origin_device"]
        for row in db.execute("SELECT id, origin_device FROM peer_todos")
    }
    found = []
    for item in todos.listing(db, project, with_done=True):
        origin = peers.get(item.id, device.id)
        found.append(
            {
                "kind": "todo",
                "key": f"{origin}:{item.id}",
                "hlc": [millis(item.touched_at), 0, device.id],
                "origin": {"device": origin, "tool": "manual", "session": ""},
                "id": item.id,
                "text": clean_text(item.text, folders),
                "who": clean_text(item.who, folders),
                "added_at": item.added_at,
                "touched_at": item.touched_at,
                "done_at": item.done_at,
            }
        )
    out.todos = len(found)
    return found

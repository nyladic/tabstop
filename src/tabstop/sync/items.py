"""The item records a bundle carries, and the rules for making them from a store.

An item is a plain dict with a `kind`, a `key`, an `hlc` and an `origin`. The kinds and the field
names are a compatibility contract from the first bundle on (tests/fixtures holds the frozen one).
Text is cleaned once, here, at the sender: secrets masked, home paths made `~`, terminal controls
removed. What never leaves is everything not built below: message text, transcript offsets,
inodes, folders and paths, problem details, test commands, agent tasks."""

import hashlib
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone

from tabstop.core import projects, secrets, textclean
from tabstop.store import refs, todos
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


AFTER = re.compile(r"(?![\w-]|\.\w)")  # a folder ends where no more of a name follows
HEX = frozenset("0123456789abcdefABCDEF")


def _decoded(text: str, start: int, count: int) -> list[tuple[str, int]]:
    """The characters of a file URL path from `start` as they decode, each with where its raw text
    ends. `%XX` is read in any case, whether it escapes a letter or a byte of a longer character,
    and a run of them is decoded together. Nothing else is changed."""
    out: list[tuple[str, int]] = []
    i = start
    while i < len(text) and len(out) < count:
        if text[i] == "%" and text[i + 1 : i + 3] and set(text[i + 1 : i + 3]) <= HEX:
            j, raw = i, bytearray()
            while (
                text[j : j + 1] == "%"
                and len(text[j + 1 : j + 3]) == 2
                and set(text[j + 1 : j + 3]) <= HEX
            ):
                raw.append(int(text[j + 1 : j + 3], 16))
                j += 3
            out += [(char, j) for char in raw.decode("utf-8", "replace")]
            i = j
        else:
            out.append((text[i], i + 1))
            i += 1
    return out


def _swap_file_urls(text: str, folders: list[str], fold: bool) -> str:
    """Each `file://` link whose path decodes to a project folder, with the folder made the token
    and any host dropped. The link is matched by the path it means, not by how it is spelled."""
    out, last = [], 0
    for found in re.finditer(r"(?i:file)://[^/\s]*", text):
        if found.start() < last:
            continue
        units = _decoded(text, found.end(), max(len(one) for one in folders) * 3 + 16)
        for folder in folders:
            end = _match(units, folder, fold)
            if end is None:
                continue
            rest = "".join(char for char, _ in units[_taken(units, end) :][:2])
            if AFTER.match(rest):
                out += [
                    text[last : found.start()],
                    text[found.start() : found.start() + 7],
                    FOLDER_TOKEN,
                ]
                last = end
                break
    out.append(text[last:])
    return "".join(out)


def _match(units: list[tuple[str, int]], folder: str, fold: bool) -> int | None:
    """The raw end of the folder at the start of the decoded units, slash runs counting as one,
    or None."""
    i = 0
    end = 0
    for char in folder:
        if char == "/":
            if i >= len(units) or units[i][0] != "/":
                return None
            while i < len(units) and units[i][0] == "/":
                end = units[i][1]
                i += 1
            continue
        if i >= len(units):
            return None
        same = units[i][0].casefold() == char.casefold() if fold else units[i][0] == char
        if not same:
            return None
        end = units[i][1]
        i += 1
    return end


def _taken(units: list[tuple[str, int]], end: int) -> int:
    return sum(1 for _, stop in units if stop <= end)


def _json_variant(folder: str) -> str:
    """The folder as a regular expression that also reads it JSON-escaped: `\\/` for a slash and
    `\\uXXXX` for a character outside ASCII, the hex in either case."""
    parts = []
    for char in folder:
        if char == "/":
            parts.append(r"(?:/|\\/)")
        elif ord(char) > 127 and ord(char) < 0x10000:
            hexed = "".join(
                f"[{d.lower()}{d.upper()}]" if d.isalpha() else d for d in f"{ord(char):04x}"
            )
            parts.append(rf"(?:{re.escape(char)}|\\u{hexed})")
        else:
            parts.append(re.escape(char))
    return "".join(parts)


def _folder_pattern(folders) -> re.Pattern | None:
    spelled = {one.rstrip("/") for one in folders if len(one.rstrip("/")) > 1}
    names = "|".join(_json_variant(one) for one in sorted(spelled, key=len, reverse=True))
    # whole path components only: not inside a longer name before it, and not followed by more of a
    # name, so /srv/shop2 and /srv/shop.git are other folders than /srv/shop. macOS folders match
    # whatever their case, other systems keep case.
    flags = re.IGNORECASE if sys.platform == "darwin" else 0
    after = r"(?![\w-]|\.\w)"
    return re.compile(rf"(?<![\w.~$/-])(?:{names}){after}", flags) if spelled else None


def clean_text(text: str, folders=()) -> str:
    """Text as it may leave or enter: masked, the project's folders made one token, home paths
    removed, terminal controls removed. Cleaning twice changes nothing."""
    text = textclean.safe(text, lines=True)
    ordered = sorted(
        (one.rstrip("/") for one in folders if len(one.rstrip("/")) > 1), key=len, reverse=True
    )
    if ordered:
        text = _swap_file_urls(text, ordered, sys.platform == "darwin")
    pattern = _folder_pattern(ordered)
    if pattern:
        text = pattern.sub(FOLDER_TOKEN, text)
    return textclean.home(secrets.mask(text))


def expand_folder(text: str, folder: str) -> str:
    """The token turned into the folder this machine runs the project in."""
    return text.replace(FOLDER_TOKEN, folder) if folder else text


def millis(moment: str) -> int:
    try:
        parsed = datetime.fromisoformat(moment.replace("Z", "+00:00"))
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


def collect(db, project: str, device: Device, folders=()) -> Collected:
    """Every item of one project that may leave this machine. Runs inside a read snapshot, so only
    notes whose message is in a folder Tabstop is on for are seen."""
    refs.authorize_all(db)
    states = action_states(db)
    erased = erased_refs(db)  # erased IDs and erased messages, held here or not
    peers = _peer_origins(db)
    rows = db.execute(
        "SELECT n.* FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = "
        f"n.event_ref WHERE n.project = ? AND {refs.AUTHORIZED_NOTE} "
        "ORDER BY n.at, n.session, n.event_ref, n.position",
        (project,),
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
                "named": clean_text(row["named"], folders),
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
        "SELECT * FROM erased_notes WHERE project = ? ORDER BY hlc_ms, key", (project,)
    ):
        if row["key"] in held:
            continue
        found.append(
            {
                "kind": "tombstone",
                "key": row["key"],
                "hlc": [row["hlc_ms"], 0, device.id],
                "origin": {
                    "device": row["origin_device"],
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

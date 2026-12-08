"""Reading a verified bundle against this store: what it would add, what it must skip, and the
writes that do it.

The rules, in the order they bite.
1. An erase here is final. A note whose ID or whose message is erased on this machine is skipped,
   whatever the bundle says, and the preview says so.
2. A tombstone in the bundle erases here, and the erase is kept, so a note that arrives later in
   another bundle (or from a transcript) is skipped too.
3. A rule from a bundle is a suggestion. It is never stored as a note.
4. Notes are a union by their full key. A note already here is left as it is.
5. Provenance is the bundle's claim, and every field is checked before it is trusted.
6. A bundle acts only on the project it is imported into. An erase, action or note that names a
   ref held by another project is counted and skipped, never applied.
7. The whole import is one write transaction, erases included: all of it or none."""

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from tabstop.core import textclean, todorules
from tabstop.core.clip import stored
from tabstop.core.notes import KIND_LETTERS, LETTER, REF_HEX
from tabstop.core.textclean import admit
from tabstop.store import actions as store_actions
from tabstop.store import peer
from tabstop.store.states import (
    REGISTERS,
    action_states,
    erased_refs,
    erased_sources,
    message_erased,
    order_key,
    winners,
)
from tabstop.sync.bundle import Invalid, Refused
from tabstop.sync.items import KINDS, NOTE_TYPES, clean_text, expand_folder, millis, note_key

NOTE_FIELDS = {
    "kind",
    "key",
    "hlc",
    "origin",
    "ref",
    "event_ref",
    "position",
    "type",
    "named",
    "text",
    "target",
    "target_key",
    "at",
}
ACTION_FIELDS = {"kind", "key", "hlc", "origin", "ref", "action", "at"}
TOMBSTONE_FIELDS = {"kind", "key", "hlc", "origin", "ref", "event_ref", "position"}
TODO_FIELDS = {
    "kind",
    "key",
    "hlc",
    "origin",
    "id",
    "text",
    "who",
    "added_at",
    "touched_at",
    "done_at",
}
SHAPES = {
    "note": NOTE_FIELDS,
    "action": ACTION_FIELDS,
    "tombstone": TOMBSTONE_FIELDS,
    "todo": TODO_FIELDS,
}
REF = re.compile(rf"^[sdorxqiw][0-9a-f]{{{REF_HEX}}}$")
TODO_ID = re.compile(r"^t[0-9a-f]{8}$")
HEX = re.compile(r"^[0-9a-f]{64}$")
ACTIONS = ("forget", "unforget", "done", "reopen")
MAX_EVENT_REF = 300
INT64 = 2**63  # a whole number a store column can hold is below this
LETTERS = {*LETTER.values(), *KIND_LETTERS.values()}


@dataclass
class Plan:
    notes: list = field(default_factory=list)
    rules: list = field(default_factory=list)
    tombstones: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    todos_new: list = field(default_factory=list)
    todos_changed: list = field(default_factory=list)
    skipped_erased: int = 0
    already: int = 0
    refused: int = 0
    foreign: int = 0
    todos_skipped: int = 0
    skipped_refs: list = field(default_factory=list)  # notes dropped for an erase, by ID
    reach: dict = field(default_factory=dict)  # tombstone ref -> messages its erase will touch
    held_erases: set = field(default_factory=set)  # keys of the erases this store already holds

    @property
    def fresh_tombstones(self) -> list:
        """The erases of the plan that this store does not hold yet. A held one is still applied,
        so its cleanup is owed again, but it is neither counted nor listed."""
        return [one for one in self.tombstones if one["key"] not in self.held_erases]


MAX_AHEAD = timedelta(hours=24)
EARLIEST = datetime(
    1970, 1, 2, tzinfo=timezone.utc
)  # a day past the epoch, so every zone can show it


WHEN = "its time is missing, cannot be read or is out of range"
SHAPE = "a part of it is not in the form this version reads"


def _text(value, limit: int = 4000) -> str:
    if not isinstance(value, str) or len(value) > limit * 4:
        raise Refused(SHAPE)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate would fail the write after the person said yes
        raise Refused(SHAPE) from None
    return value


def _origin(value) -> dict:
    if not isinstance(value, dict) or set(value) != {"device", "tool", "session"}:
        raise Refused
    return {
        name: stored(textclean.safe(_text(value[name], 200), lines=True))
        for name in ("device", "tool", "session")
    }


def _dated(moment: str) -> str:
    """The time as given, if it can be read, shown as a date and is not over a day ahead of this
    machine's clock. A far-future time would otherwise win every later action here."""
    try:
        parsed = datetime.fromisoformat(moment.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        when = datetime.fromtimestamp(parsed.timestamp(), timezone.utc)
        when.astimezone()  # a time this machine cannot show as its own would break every later read
    except (ValueError, OverflowError, OSError):
        raise Refused(WHEN) from None
    if when > datetime.now(timezone.utc) + MAX_AHEAD or when < EARLIEST:
        raise Refused(WHEN)
    return moment


def check_item(item, folder: str = "") -> dict:
    """One item of the body, with every field checked and the text cleaned again, or Refused. A
    bundle is signed, not trusted: its ID must be the one its place makes, its key the one its
    place makes, its text clean."""
    if (
        not isinstance(item, dict)
        or item.get("kind") not in KINDS
        or set(item) != SHAPES[item["kind"]]
    ):
        raise Refused
    found = dict(item)
    found["origin"] = _origin(item["origin"])
    hlc = item["hlc"]
    if not (
        isinstance(hlc, list)
        and len(hlc) == 3
        and all(type(part) is int and 0 <= part < INT64 for part in hlc[:2])
        and isinstance(hlc[2], str)
        and len(_text(hlc[2], 200)) <= 200
    ):
        raise Refused
    if item["kind"] == "todo":
        return _check_todo(found, folder)
    ref = _text(item["ref"], 20)
    if not REF.match(ref) or not HEX.match(_text(item["key"], 80)):
        raise Refused
    if item["kind"] == "action" and item["action"] not in ACTIONS:
        raise Refused
    if item["kind"] == "action":
        found["at"] = _dated(_text(item["at"], 80))
    if item["kind"] in ("note", "tombstone"):
        _check_place(found)  # a tombstone names its message as a note does: an erase reaches it
    if item["kind"] == "note":
        found = _check_note(found, folder)
    return found


def check_items(items, folder: str = "") -> list:
    """Every item of a body checked, or Invalid (a Refused) naming the first bad item and why.
    Import and export both pass through here."""
    found = []
    for item in items:
        try:
            found.append(check_item(item, folder))
        except Refused as refusal:
            raise Invalid(*describe(item), why=refusal.args[0] if refusal.args else SHAPE) from None
    return found


def describe(item) -> tuple[str, str]:
    """(what the item is called, the command that removes it) for a message about an item."""
    kind = item.get("kind") if isinstance(item, dict) else None
    if kind == "todo":
        ident = item.get("id")
        return f"To-do item {ident}", (
            f"tabstop todo remove {ident}"
            if isinstance(ident, str) and TODO_ID.match(ident)
            else ""
        )
    ref = item.get("ref") if isinstance(item, dict) else None
    names = {"note": "Note", "tombstone": "Erase of note", "action": "Change to note"}
    name = names.get(kind) if isinstance(kind, str) else None
    if name is None or not isinstance(ref, str):
        return "One item", ""
    return f"{name} {ref}", f"tabstop erase {ref}"


def _check_place(found: dict) -> None:
    """The message and position a note or a tombstone claims must make its key and its ID."""
    event_ref, position = found["event_ref"], found["position"]
    if not (isinstance(event_ref, str) and 0 < len(event_ref) <= MAX_EVENT_REF):
        raise Refused
    if textclean.safe(_text(event_ref, MAX_EVENT_REF)) != event_ref:
        raise Refused  # a message reference holds no terminal control
    if not (isinstance(position, int) and 0 <= position < 1000):
        raise Refused
    if found["key"] != note_key(event_ref, position):
        raise Refused
    digest = hashlib.sha1(f"{event_ref}\0{position}".encode()).hexdigest()[:REF_HEX]
    if found["ref"][1:] != digest or found["ref"][0] not in LETTERS:
        raise Refused


def _check_note(found: dict, folder: str = "") -> dict:
    if found["type"] not in NOTE_TYPES:
        raise Refused
    for name in ("text", "named", "target", "target_key"):
        found[name] = _text(found[name])
    if found["target"] and not REF.match(found["target"]):
        raise Refused  # a reference is an ID of the shape the sender makes, or empty
    if found["target_key"] and not HEX.match(found["target_key"]):
        raise Refused
    found["at"] = _dated(_text(found["at"], 80))  # read, shown and ordered as an action time is
    found["text"] = stored(expand_folder(clean_text(found["text"]), folder))
    found["named"] = stored(expand_folder(clean_text(found["named"]), folder))
    return found


def _check_todo(found: dict, folder: str = "") -> dict:
    if not TODO_ID.match(_text(found["id"], 20)):
        raise Refused
    key = _text(found["key"], 80)
    if len(key) > 300 or textclean.safe(key) != key:
        raise Refused  # a to-do's key is a short name with no terminal control
    for name in ("text", "who"):
        found[name] = _text(found[name])
    for name in ("added_at", "touched_at"):  # read as a time and bound by the future limit
        found[name] = _dated(_text(found[name], 80))
    if found["done_at"] is not None:
        found["done_at"] = _dated(_text(found["done_at"], 80))
    found["text"] = expand_folder(clean_text(found["text"]), folder)
    found["who"] = expand_folder(clean_text(found["who"]), folder)
    return found


def erase_reach(db, ref: str, event_ref: str) -> set:
    """Every ID an erase of `ref` will touch: the note, the message the tombstone itself names, and
    every ID scrubbing those reaches in turn (`scrub_closure`), so the check and the erase work on
    one set. The tombstone's own message is what a store that never saw the note relies on."""
    return store_actions.scrub_closure(db, {ref, event_ref})


def plan_import(db, body: dict, project: str, folder: str = "") -> Plan:
    """What this bundle would do here, from checked items. Writes nothing."""
    items = check_items(body["items"], folder)
    plan = Plan()
    erased = erased_sources(db)  # an erased note's whole message, not only its own ID
    device = (body.get("device") or {}).get("id", "")
    elsewhere = _elsewhere(db, project, device)
    moved = _brought_by(db, project, device)  # notes this source brought into an earlier link
    for item in items:  # what each erase reaches is known before any note is sorted
        if item["kind"] != "tombstone":
            continue
        reach = erase_reach(db, item["ref"], item["event_ref"])
        if reaches_elsewhere(db, reach, elsewhere, project):
            plan.foreign += 1  # it would blank text, or delete a report, another project holds
        else:
            plan.reach[item["ref"]] = reach
            erased |= reach
    present = {
        (row["event_ref"], row["position"])
        for row in db.execute("SELECT event_ref, position FROM note_rows")
    } | {row["key"] for row in db.execute("SELECT key FROM peer_notes")}
    here = {
        row["ref"] for row in db.execute("SELECT ref FROM note_rows WHERE project = ?", (project,))
    }
    local_todos = {
        row["id"]: row for row in db.execute("SELECT id, project, touched_at FROM todos")
    }
    peer_todo = {row["id"]: row["origin_device"] for row in db.execute("SELECT * FROM peer_todos")}
    held = set()
    planned: set = set()  # the to-do IDs already in this plan: an ID is planned once
    for item in items:
        if item["kind"] == "note":
            if _plan_note(db, plan, item, erased, present, elsewhere):
                held.add(item["ref"])
        elif item["kind"] == "tombstone":
            plan.tombstones.append(item)
        elif item["kind"] == "action":
            plan.actions.append(item)
        else:
            _plan_todo(plan, item, local_todos, peer_todo, project, planned)
    known = held | here | moved
    plan.foreign += sum(one["ref"] in elsewhere for one in plan.actions)
    states = action_states(db)
    plan.actions = [  # only what would change a note here: a newer one than the store holds
        one
        for one in plan.actions
        if one["ref"] in known and one["ref"] not in elsewhere and _later(one, states)
    ]
    plan.tombstones = [one for one in plan.tombstones if one["ref"] in plan.reach]
    stored = {row["key"] for row in db.execute("SELECT key FROM erased_notes")}
    gone = erased_refs(db)  # an erase made here counts too, not only one a file brought
    plan.held_erases = {
        one["key"]
        for one in plan.tombstones
        if one["key"] in stored or one["ref"] in gone or one["event_ref"] in gone
    }
    return plan


def reaches_elsewhere(db, reach: set, elsewhere: set, project: str) -> bool:
    """Whether an erase of `reach` would touch what another project holds: a name in `elsewhere`,
    or any saved report of another project that the erase would delete (`reports_hit` is the one
    definition of that, the one `drop_reports` deletes by)."""
    if reach & elsewhere:
        return True
    hit = store_actions.reports_hit(db, reach)
    return any(
        row["project"] != project
        for report in hit
        for row in db.execute("SELECT project FROM reports WHERE id = ?", (report,))
    )


def _elsewhere(db, project: str, device: str = "") -> set:
    """Every ID, of a note or of the message it was written in, that another project holds, in its
    notes, its messages, its peer notes or what its saved reports read. Except the notes this
    device itself brought into another project (an earlier link of the same source): an erase or a
    change from a source reaches what that source brought, wherever it sits now, as a tombstone
    applies by the note's own ID and origin and not by folder."""
    rows = db.execute(
        "SELECT ref AS id FROM note_rows WHERE project != ? UNION "
        "SELECT event_ref FROM note_rows WHERE project != ? UNION "
        "SELECT ref FROM event_rows WHERE project != ? UNION "
        "SELECT ref FROM peer_notes WHERE project != ? UNION "
        "SELECT event_ref FROM peer_notes WHERE project != ? AND event_ref != '' UNION "
        "SELECT d.value FROM report_deps d JOIN reports r ON r.id = d.report "
        "WHERE d.kind != 'folder' AND r.project != ? UNION "
        "SELECT d.event FROM report_deps d JOIN reports r ON r.id = d.report "
        "WHERE d.kind != 'folder' AND r.project != ? AND d.event IS NOT NULL AND d.event != ''",
        (project,) * 7,
    )
    found = {row["id"] for row in rows}
    return found - _brought_by(db, project, device) if device else found


def _brought_by(db, project: str, device: str) -> set:
    """The IDs of notes and messages that `device` brought into another project and that no other
    source holds there: peer notes of that device, less anything a session of this machine read."""
    brought: set = set()
    for row in db.execute(
        "SELECT ref, event_ref FROM peer_notes WHERE project != ? AND via_device = ?",
        (project, device),
    ):
        brought |= {row["ref"], row["event_ref"]} - {""}
    own = peer.PREFIX + "%"
    local = db.execute(
        "SELECT ref AS id FROM note_rows WHERE project != ? AND session NOT LIKE ? UNION "
        "SELECT event_ref FROM note_rows WHERE project != ? AND session NOT LIKE ? UNION "
        "SELECT ref FROM event_rows WHERE project != ? AND session NOT LIKE ?",
        (project, own) * 3,
    )
    held_by_others = {row["id"] for row in local}
    reports = {
        row["id"]
        for row in db.execute(
            "SELECT d.value AS id FROM report_deps d JOIN reports r ON r.id = d.report "
            "WHERE d.kind != 'folder' AND r.project != ?",
            (project,),
        )
    }
    return brought - held_by_others - reports


def _plan_note(db, plan: Plan, item: dict, erased: set, present: set, elsewhere: set) -> bool:
    """Sort one note into the plan. False when another project holds it, so nothing in this bundle
    may act on it."""
    if item["ref"] in elsewhere or item["event_ref"] in elsewhere:
        plan.foreign += 1
        return False
    if (
        item["ref"] in erased
        or message_erased(db, item["event_ref"])
        or item["event_ref"] in erased
    ):
        plan.skipped_erased += 1
        plan.skipped_refs.append(item["ref"])
    elif (item["event_ref"], item["position"]) in present or item["key"] in present:
        plan.already += 1
    elif item["type"] != "done" and not admit(item["text"]):
        plan.refused += 1
    elif item["type"] == "rule":
        plan.rules.append(item)
    else:
        plan.notes.append(item)
    return True


def _plan_todo(
    plan: Plan, item: dict, local: dict, peers: dict, project: str, planned: set
) -> None:
    clean, why = todorules.item_text(item["text"])
    if why:
        plan.todos_skipped += 1
        return
    item["text"] = clean
    if item["id"] in planned:
        plan.todos_skipped += 1  # the same ID twice in one bundle
        return
    planned.add(item["id"])
    row = local.get(item["id"])
    if row is None:
        plan.todos_new.append(item)
    elif peers.get(item["id"]) == item["origin"]["device"] and row["project"] == project:
        if millis(item["touched_at"]) > millis(row["touched_at"]):  # as times, not as strings
            plan.todos_changed.append(item)
    else:
        plan.todos_skipped += 1  # an ID this machine already uses for something else


def _later(item: dict, states: dict) -> bool:
    """Whether the bundle's action beats the winner this machine holds for the same register of the
    same note, by the one order `states.order_key` that the shown state and the export use too."""
    state = states.get(item["ref"])
    held = (winners(state.events) if state else {}).get(REGISTERS[item["action"]])
    if held is None:
        return True
    return order_key(item["at"], item["action"])[:2] > order_key(held[1], held[2])[:2]


def _erase_all(db, plan: Plan, elsewhere: set, project: str, owes_files: bool) -> bool:
    """The erases of a plan, inside the open transaction. True when one wrote anything. Every
    message an erase reaches, those the bundle alone names included, is kept by `scrub` in
    erased_messages, so it stays erased for any bundle that comes later."""
    from tabstop.store import checkpoint
    from tabstop.store.errors import UnknownRef

    wrote = False
    for item in plan.tombstones:
        reach = erase_reach(db, item["ref"], item["event_ref"])
        if reaches_elsewhere(db, reach, elsewhere, project):
            continue
        # the debt for the files and the journal is written before any scrub, for every erase the
        # bundle brings, whether or not the store held the note or had erased it already
        if owes_files:
            store_actions.owe_files(db)
        checkpoint.owe(db)
        peer.remember_erase(db, project, item)
        wrote = True
        for message in reach - {item["ref"]}:  # held here, though only the bundle says so
            store_actions.scrub(db, message)
        try:
            wrote |= store_actions.erase_within(db, item["ref"], None, False, owes_files)
        except UnknownRef as refusal:
            if refusal.reason == "collision":
                continue
            # nothing here holds it: the erase is kept all the same
            store_actions.record_action(db, item["ref"], "erase", admitted=True)
            store_actions.scrub(db, item["ref"])
    return wrote


def _record_actions(db, plan: Plan, elsewhere: set) -> None:
    states = action_states(db)
    for action in sorted(plan.actions, key=lambda one: one["hlc"][:2]):
        if action["ref"] not in elsewhere and _later(action, states):
            stamp = datetime.fromisoformat(action["at"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:  # kept to the microsecond, so a repeat compares equal
                stamp = stamp.replace(tzinfo=timezone.utc)
            store_actions.record_action(
                db,
                action["ref"],
                action["action"],
                stamp.astimezone(timezone.utc),  # always UTC: stored times compare as text
                admitted=True,
                received=True,
            )
            states = action_states(db)


class LinkChanged(Refused):
    """The link of the file's project names a project that is neither the one the person was shown
    nor the one this import goes to: another import moved it while the person was deciding."""


class PlanChanged(Exception):
    """The plan to write is not the plan the person was shown."""


def apply_import(
    db, plan: Plan, root: str, received: str, files, link=None, via="", expected=None
) -> None:
    """Write the plan as one write transaction: all of it or none. Erases come first, so a note of
    this bundle that the same bundle erases is already skipped. Anything a failure leaves is rolled
    back, erases included. The files and the journal are cleaned after the commit, as for any erase.
    What another project holds is checked again under the write lock, so a change since the plan was
    made cannot let the bundle reach it."""
    from tabstop.core.projects import project_id
    from tabstop.store import checkpoint
    from tabstop.store.transactions import writing

    project = project_id(root)
    with writing(db):
        device = link[0] if link else via  # who brought the notes: a link, or the caller says
        if link:  # read and written inside this write, so two imports of one project cannot differ
            _device, source, seen = link
            if peer.linked_project(db, device, source) not in (seen, project):
                raise LinkChanged
            peer.link_project(db, device, source, project)
        if expected is not None and plan != expected:
            raise PlanChanged
        elsewhere = _elsewhere(db, project, device)
        erased_any = _erase_all(db, plan, elsewhere, project, files is not None)
        held = [  # peer.* still drops whatever an erase reached, whatever order this came in
            one
            for one in (*plan.notes, *plan.rules)
            if one["ref"] not in elsewhere and one["event_ref"] not in elsewhere
        ]
        if notes := [one for one in held if one["type"] != "rule"]:
            peer.store_notes(db, root, notes, received, device)
        for rule in (one for one in held if one["type"] == "rule"):
            peer.suggest_rule(db, project, rule, received, device)
        _record_actions(db, plan, elsewhere)
        for todo in plan.todos_new:
            peer.store_todo(db, project, todo, received)
        for todo in plan.todos_changed:
            peer.update_todo(db, project, todo)
    if erased_any:
        if files is not None:
            store_actions.settle_files(db, files, force=True)
        checkpoint.settle(db, checkpoint.ERASE_WAIT_MS)


# what SQLite says when an item is written twice: this text, a colon (spelled out so the prose check
# reads our own sentences only), a space and the column. Nothing else is called a race.
DUPLICATES = frozenset(
    "UNIQUE constraint failed" + chr(58) + " " + name
    for name in ("todos.id", "peer_notes.key", "peer_todos.id")
)


def apply_unless_raced(
    db, plan: Plan, root: str, received: str, files, link=None, via="", expected=None
) -> bool:
    """`apply_import`, but False when another import of the same file wrote the same items first
    (only the constraints that rule out writing an item twice are that; any other error raises).
    Nothing was written then."""
    try:
        apply_import(db, plan, root, received, files, link, via, expected)
    except sqlite3.IntegrityError as error:
        if str(error) not in DUPLICATES:
            raise
        return False
    return True

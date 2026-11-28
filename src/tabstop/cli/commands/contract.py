"""The four calls of JSON contract 2, as a reader program reads them.

They are status, search, show and whats-new.

Each call is built inside one read snapshot, so what it prints is one consistent picture.
docs/json-contract.md says how each choice was made.
"""

import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.output import INTERNAL, STARTED, contract_error
from tabstop.cli.snapshot import in_view, visible_projects, who_of
from tabstop.core import contracttext as ct
from tabstop.core import history as past
from tabstop.core import readctx
from tabstop.core import view as views
from tabstop.core.readtypes import Rendered
from tabstop.core.testparse import display_command, strip_secrets
from tabstop.core.testruns import ALLOWED, allow_folders
from tabstop.render import git, text
from tabstop.render import notes as render_notes
from tabstop.render import search as render_search
from tabstop.render import status as render_status
from tabstop.store import errors, refs
from tabstop.store import search as store_search
from tabstop.store.meta import meta_value
from tabstop.store.scope import scope_folders

MOST = {"projects": 50, "decided": 10, "rules": 10, "commits": 10, "tests": 10}
MOST |= {"problems": 10, "results": 20, "notes": 5, "turn": 16, "history": 10, "events": 50}
BUDGET = 120 * 1024
GIT_SECONDS = 5.0  # git is not asked after this long; each of its two steps takes 4 s at most
CURSOR = re.compile(r"c1\.([0-9a-f]{1,16})\.(\d{1,9})\.(\d{1,12})")
VERDICTS = {
    "passed": ("passed", "exit_status"),
    "failed": ("failed", "exit_status"),
    "output says passed": ("passed", "output"),
    "output says failed": ("failed", "output"),
    "unclear": ("unclear", "none"),
}
NOTE_KINDS = ("state", "decided", "rule")


class Refusal(Exception):
    """A request the call cannot answer: the contract's error code, and a sentence for a reader."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def answer(db, command: str, options) -> None:
    """Build one document in a read snapshot and print it, or print the error document."""
    now = datetime.now(timezone.utc)
    held: dict = {}

    def build(ctx):
        held.clear()
        try:
            doc = document(db, ctx, command, options, now)
        except Refusal:
            held["refusal"] = sys.exc_info()[1]
            return Rendered("")
        return Rendered(json.dumps(doc) + "\n")

    delivery = readctx.read_surface(db, build, refused=lambda why: held.update(why=why))
    if delivery is None:
        if held.get("why") == "rebuilding":
            contract_error("not_ready", "Tabstop is rebuilding its store, try again in a minute")
        contract_error("internal", INTERNAL)
    if "refusal" in held:
        contract_error(held["refusal"].code, held["refusal"].message)
    emit.delivered(delivery.text)


def document(db, ctx, command: str, options, now: datetime) -> dict:
    """The document of one call."""
    if command == "status":
        return status_document(db, options.project or "", now)
    if command == "search":
        return search_document(
            db,
            ctx,
            " ".join(options.words),
            bool(getattr(options, "scripts", False)),
            bool(getattr(options, "full", False)),
        )
    if command == "show":
        return show_document(db, options.id, now)
    return whats_new_document(db, ctx, options.since or "", now)


def stamp(count: int, what: str = "entries") -> str:
    return f"{count} {what} {'was' if count == 1 else 'were'} left out"


def made(rows, make, most: int) -> tuple[list, int]:
    """The first `most` rows that can be made into entries, and how many it had to skip."""
    kept: list = []
    skipped = 0
    for row in rows:
        if len(kept) == most:
            break
        try:
            kept.append(make(row))
        except ct.Unusable:
            skipped += 1
    return kept, skipped


# status


def newest_moments(db, keys: list[str]) -> dict[str, str]:
    """Each project's newest authorized event as printed UTC, compared as moments.

    The stored times are compared as text elsewhere, which is exact only when every time ends in
    `Z`. This also takes the newest normalized time key over the same authorized events, so a time
    stored with another offset sorts where it belongs. A project with neither usable time is left
    out.
    """
    newest = views.newest_authorized(db, scope_folders(db))
    have = views.snapshot_tables(db)
    keyed = (
        {
            row[0]: row[1]
            for row in db.execute(
                "SELECT e.project, MAX(e.at_key) FROM events e WHERE e.project != '' AND "
                f"{views.authorized_event(have)} GROUP BY e.project"
            )
        }
        if have
        else {}
    )
    found = {}
    for key in keys:
        moments = []
        with contextlib.suppress(ct.Unusable):
            moments.append(ct.when(newest.get(key, "")))
        if keyed.get(key) is not None:
            with contextlib.suppress(ct.Unusable):
                moments.append(ct.from_key(keyed[key]))
        if moments:
            found[key] = max(moments)  # one fixed width, so text order is time order
    return found


def choose(db, seen, name: str) -> list[str]:
    """The projects a status covers: all of them, or the one that was named."""
    if not name:
        return views.active_projects(db, seen, temporary=True)
    key, matches = views.resolve(db, seen, name)
    if matches:
        raise Refusal("ambiguous_project", f"{len(matches)} folders are named {name}")
    if not key or not refs.has_project(db, key):
        raise Refusal("unknown_project", f"no project named {name}")
    return [key]


def item(note, ids, limit: int = 400) -> dict:
    """A note as an Item."""
    words = ct.words(text.shown(note.text, note.session), limit)
    if words is None:
        raise ct.Unusable("text")
    return {"id": ids.usable(note.ref), "date": ct.when(note.at), "text": words}


def commit(row: dict) -> dict:
    subject = ct.words(row["subject"], 200)
    if subject is None or not re.fullmatch(r"[0-9a-f]{7,40}", row["sha"]):
        raise ct.Unusable("commit")
    return {"sha": row["sha"], "subject": subject, "date": ct.when(row["at"])}


def problem(found) -> str:
    line = ct.words(found.detail, 300)
    if line is None:
        raise ct.Unusable("problem")
    return line


def command_of(raw: str) -> str | None:
    """A test command as stored: a credential hides all of it, else secret values are stripped."""
    if ct.redact(raw) == ct.REDACTED:
        return ct.REDACTED
    return ct.words(display_command(strip_secrets(raw)), 80)


def verdict(run: dict) -> dict:
    """A test run as the contract says it: its command, and how the verdict was reached."""
    found = VERDICTS.get(run["result"])
    command = command_of(run["command"])
    if found is None or command is None:
        raise ct.Unusable("test")
    return {
        "command": command,
        "verdict": found[0],
        "evidence": found[1],
        "date": ct.when(run["at"]),
    }


def runs_of(db, project: str):
    """A project's newest test runs from the main session; a subagent's runs are never shown."""
    allow_folders(db)
    return db.execute(
        "SELECT at, result, command FROM test_runs WHERE project = ? AND hidden = 0 AND agent = '' "
        f"AND {ALLOWED} ORDER BY at DESC, id DESC",
        (project,),
    )


def git_open() -> bool:
    """Whether git may still be asked, so a slow disk cannot pass the reader program's
    10 seconds."""
    return time.monotonic() - STARTED < GIT_SECONDS


def from_git(root: str) -> tuple[str, list[dict], int, bool]:
    """A project's branch and commits read live; the last part says git ran out of time."""
    if not git_open():
        return "", [], 0, True
    commits, skipped = made(git.latest_commits(root, MOST["commits"])[0], commit, MOST["commits"])
    if not git_open():
        return "", commits, skipped, True
    return git.branch_of(root) or "", commits, skipped, False


def entry(db, seen, key: str, ids, now: datetime, active: str) -> dict:
    """One project's status, or Unusable when its name or last activity cannot be carried."""
    name = ct.words(seen.names.get(key, key), 400)
    if name is None:
        raise ct.Unusable("name")
    groups = {slot: group for _, slot, group in render_status.status_sections(db, seen, key, now)}
    left, lists = 0, {}
    for slot, label in (("decisions", "decided"), ("rules", "rules")):
        lists[label], more = made(reversed(groups[slot]), lambda note: item(note, ids), MOST[label])
        left += more
    stopped, more = made(groups["state"][:1], lambda note: item(note, ids), 1)
    branch, commits, skipped, late = from_git(seen.roots.get(key, ""))
    tests, more_tests = made(runs_of(db, key), verdict, MOST["tests"])
    found = [f for f in render_notes.current_findings(seen.findings, now) if f.project == key]
    problems, _ = made(reversed(found), problem, MOST["problems"])
    left += more + skipped + more_tests
    for line in ("commits and branch were not read in time",) * late + (stamp(left),) * bool(left):
        problems = [line, *problems][: MOST["problems"]]
    return {
        "name": name,
        "branch": ct.words(branch, 400) or "",
        "last_active": ct.when(active),
        "stopped_at": stopped[0] if stopped else None,
        "decided": lists["decided"],
        "rules": lists["rules"],
        "commits": commits,
        "tests": tests,
        "problems": problems,
    }


def fit(projects: list[dict], now: str) -> dict:
    """The document, with projects taken from the end of the list until it fits the budget."""
    sizes = [len(json.dumps(one)) + 2 for one in projects]
    base = len(json.dumps({"contract": 2, "kind": "status", "as_of": now, "projects": []}))
    while projects and base + sum(sizes) > BUDGET:
        projects.pop()
        sizes.pop()
    return {"contract": 2, "kind": "status", "as_of": now, "projects": projects}


def status_document(db, name: str, now: datetime) -> dict:
    seen = views.view(db, now)
    ids = ct.Printed(db)
    keys = choose(db, seen, name)
    newest = newest_moments(db, keys)
    keys = sorted((key for key in keys if key in newest), key=newest.__getitem__, reverse=True)
    projects: list = []
    for key in keys:
        if len(projects) == MOST["projects"]:
            break
        try:
            projects.append(entry(db, seen, key, ids, now, newest[key]))
        except ct.Unusable:
            continue
    projects.sort(key=lambda one: one["last_active"], reverse=True)  # by the UTC form printed
    return fit(projects, ct.when(now.isoformat()))


# search


def snippet(row, pattern) -> str:
    """The part of a message around its first match, one line of at most 240 bytes.

    A credential anywhere in the message hides the whole snippet, so a cut can never leave half of
    one.
    """
    from tabstop.core import textclean
    from tabstop.core.textclean import safe  # the contract masks with its own rules below

    plain = safe(textclean.home(text.shown(text.without_paste_tags(row["text"]))))
    if ct.redact(ct.plain(plain)) == ct.REDACTED:
        return ct.REDACTED
    around = render_search.around_match(plain, pattern, 120)
    return ct.cut(ct.plain(around), 240)


def search_document(db, ctx, query: str, scripts: bool = False, full: bool = False) -> dict:
    from tabstop.cli.commands import search as finding

    echo = ct.words(query, 200)
    if echo is None or len(query.encode()) > 200:
        raise Refusal("bad_request", "the search is empty or longer than 200 bytes")
    hits = finding.find_hits(db, ctx, query, True, scripts)
    ids = ct.Printed(db)
    pattern = render_search.match_pattern(store_search.search_terms(hits.searched))
    names = hits.names

    def hit(row) -> dict:
        project = ct.words(names.get(row["project"], "-"), 400)
        if project is None:
            raise ct.Unusable("project")
        return {
            "id": ids.usable(row["ref"]),
            "project": project,
            "who": who_of(row),
            "time": ct.when(row["at"]),
            "snippet": snippet(row, pattern),
        }

    # --full lifts the caps; the byte budget still bounds the document, and total stays the count
    results, _ = made(hits.rows, hit, len(hits.rows) if full else MOST["results"])
    standing = hits.notes if hits.notes_mode == "all" else []
    most_notes = len(standing) if full else MOST["notes"]
    notes, _ = made(standing, lambda found: item(found[0], ids), most_notes)
    document = {
        "contract": 2,
        "kind": "search",
        "query": echo,
        "total": len(hits.rows),
        "results": results,
        "notes": notes,
    }
    while full and (results or notes) and len(json.dumps(document)) > BUDGET:
        (results if len(results) > len(notes) else notes).pop()  # the longer list gives one up
    return document


# show


def stored_id(db, seen, given: str) -> str:
    """The stored id a printed one names: whole, else as a unique prefix of 6 or more."""
    stored = sorted(set(ct.Printed(db).stored()))
    for matches in (
        [one for one in stored if ct.printed(one) == given],
        [one for one in stored if ct.printed(one).startswith(given)],
    ):
        found = [one for one in matches if refs.eligible_ref(db, one) and not hidden(seen, one)]
        if len(found) > 1:
            raise Refusal("ambiguous_id", f"{given} starts more than one id")
        if found:
            return found[0]
    raise Refusal("unknown_id", f"no message or note has the id {given}")


def hidden(seen, ref: str) -> bool:
    """Whether the person forgot or erased this id."""
    state = seen.states.get(ref)
    return bool(state and (state.erased or not state.visible))


def show_document(db, given: str, now: datetime) -> dict:
    if not ct.ID.fullmatch(given):
        raise Refusal("bad_request", "an id is 6 to 64 lowercase letters and digits")
    seen = views.view(db, now)
    ref = stored_id(db, seen, given)
    if hidden(seen, ref):
        raise Refusal("unknown_id", f"no message or note has the id {given}")
    shown = visible_projects(db, seen)
    note = next((one for one in seen.statuses if one.ref == ref), None)
    if note is not None and ref in seen.authorized:
        return note_document(db, seen, shown, given, note)
    return turn_document(db, seen, shown, given, ref)


def note_document(db, seen, shown, given: str, note) -> dict:
    rows = past.history(seen, note.ref)
    if note.type not in NOTE_KINDS or note.project not in shown or hidden(seen, note.ref):
        raise Refusal("unknown_id", f"no message or note has the id {given}")
    assert rows is not None  # an authorized note, which the refusal above checked
    ids = ct.Printed(db)
    body, cut = ct.note_text(text.shown(note.text, note.session), 2000)
    by_ref = {one.ref: one for one in seen.statuses}
    others = [by_ref[row["id"]] for row in rows if row["id"] != note.ref and row["id"] in by_ref]
    visible = [one for one in others if not hidden(seen, one.ref)]
    older, _ = made(visible[::-1], lambda one: item(one, ids), len(visible))  # newest first
    history = older[: MOST["history"]][::-1]
    members = {row["id"] for row in rows}
    unseen = any(by_ref[one].target and by_ref[one].target not in members for one in members)
    # a forgotten replacer of a member leaves no edge in the view, so look for it here. Only one the
    # view would have accepted counts: the same project and type, and not a done note
    left_out = any(
        one.target in members
        and hidden(seen, one.ref)
        and one.project == by_ref[one.target].project
        and one.type == by_ref[one.target].type
        and one.type != "done"
        for one in seen.statuses
        if one.target in by_ref
    )
    truncated = cut or len(history) < len(others) or unseen or left_out
    return {
        "contract": 2,
        "kind": "show",
        "id": given,
        "project": ct.words(seen.names.get(note.project, "-"), 400) or "-",
        "type": "note",
        "turn": [],
        "note": {"kind": note.type, "text": body or "", "history": history},
        "truncated": truncated,
    }


def turn_document(db, seen, shown, given: str, ref: str) -> dict:
    from tabstop.cli.commands.show import locate_turn

    try:
        row, turn, name = locate_turn(db, seen, ref, None, lambda one: in_view(db, one, shown))
    except errors.UnknownRef:
        raise Refusal("unknown_id", f"no message or note has the id {given}") from None
    members = [one for one in turn if not hidden(seen, one["ref"])]
    messages, cut = [], len(members) < len(turn) or erased_neighbour(db, row)
    cut = cut or any(one.get("cut") for one in members)  # a forgotten note line was left out
    for one in members:
        body, over = ct.message(text.shown(text.without_paste_tags(one["text"])), 2000)
        try:
            when = ct.when(one["at"])
        except ct.Unusable:
            body = None
        if body is None:
            cut = True
            continue
        messages.append({"who": who_of(one), "time": when, "text": body, "_ref": one["ref"]})
        cut = cut or over
    if not messages:
        raise Refusal("unknown_id", f"no message or note has the id {given}")
    messages, window = window_of(messages, ref)
    return {
        "contract": 2,
        "kind": "show",
        "id": given,
        "project": ct.words(name, 400) or "-",
        "type": "message",
        "turn": [{key: one[key] for key in ("who", "time", "text")} for one in messages],
        "note": None,
        "truncated": cut or window,
    }


def erased_neighbour(db, row) -> bool:
    """Whether a message of this turn was erased, so its text is gone from the store."""
    return bool(
        row is not None
        and db.execute(
            "SELECT 1 FROM event_rows WHERE session = ? AND turn = ? AND text = '' "
            "AND how IN ('typed', 'script', 'reply') LIMIT 1",
            (row["session"], row["turn"]),
        ).fetchone()
    )


def window_of(messages: list[dict], ref: str) -> tuple[list[dict], bool]:
    """At most 16 messages, the first ones, or those ending with the one that was asked for."""
    most = MOST["turn"]
    if len(messages) <= most:
        return messages, False
    at = next((n for n, one in enumerate(messages) if one["_ref"] == ref), 0)
    start = max(at - most + 1, 0) if at >= most else 0
    return messages[start : start + most], True


# whats-new


def file_number(db) -> int:
    """A store's number while it has no store_id: its file's inode, which a contract call can read
    without writing. A recreated file has another one, so an old cursor starts over."""
    path = db.execute("PRAGMA database_list").fetchone()["file"]
    try:
        return os.stat(path).st_ino % 1000000007 + 1
    except OSError:
        return 0


def read_cursor(since: str, stores: set, generation: int, top: int) -> int | None:
    """The sequence number a cursor stands at, or None when this store cannot read it."""
    found = CURSOR.fullmatch(since)
    if not found or int(found.group(1), 16) not in stores or int(found.group(2)) != generation:
        return None
    return int(found.group(3)) if int(found.group(3)) <= top else None


def whats_new_document(db, ctx, since: str, now: datetime) -> dict:
    # A cursor made before the store had its store_id carries the file's number, which still
    # names this file, so it carries on after a plain command adds the store_id.
    inode = file_number(db)
    store = meta_value(db, "store_id") or inode
    generation, top = ctx.snapshot.rebuild_generation, ctx.snapshot.top
    after = read_cursor(since, {store, inode} - {0}, generation, top) if since else None
    seen = views.view(db, now)
    candidates = gather(db, seen, after or 0)
    ids = ct.Printed(db)
    first_call = after is None
    events: list = []
    skipped = 0
    newest = None
    for number, build in candidates[::-1] if first_call else candidates:
        if first_call and len(events) == MOST["events"]:
            break
        try:
            events.append(build(ids))
        except ct.Unusable:
            skipped += 1
        newest = number if newest is None else max(newest, number)
    events.sort(key=lambda one: one["_seq"])
    over = max(len(events) - MOST["events"], 0)
    sent = [{key: value for key, value in one.items() if key != "_seq"} for one in events[over:]]
    cursor = newest if newest is not None else top if first_call else after
    # Nothing new gives the same cursor back, even one that names the store by its file.
    same = not first_call and newest is None
    return {
        "contract": 2,
        "kind": "whats_new",
        "cursor": since if same else f"c1.{store:x}.{generation}.{cursor}",
        "reset": first_call and bool(since),
        "dropped": skipped + over,
        "events": sent,
    }


def gather(db, seen, after: int) -> list[tuple[int, Callable]]:
    """Every event after a number that the person may still see, as (number, how to make it)."""
    shown = views.not_shut_out(db, seen)

    def visible(note) -> bool:
        return (
            note is not None
            and note.project in shown
            and note.ref in seen.authorized
            and not hidden(seen, note.ref)
        )

    found = []
    for note in seen.statuses:
        if note.seq > after and visible(note):
            found.append((note.seq, lambda ids, note=note: note_event(seen, ids, note)))
    allow_folders(db)
    for run in db.execute(
        f"SELECT * FROM test_runs WHERE seq > ? AND hidden = 0 AND agent = '' AND {ALLOWED} "
        "ORDER BY seq",
        (after,),
    ):
        if run["project"] in shown:
            found.append((run["seq"], lambda _, run=run: run_event(seen, run)))
    return sorted(found, key=lambda one: one[0])


def event(seen, project: str, number: int, ident: str, at: str, kind: str, words: str) -> dict:
    name = ct.words(seen.names.get(project, "-"), 80)
    body = ct.words(words, 120)
    if name is None or body is None:
        raise ct.Unusable("text")
    return {
        "id": ident,
        "time": ct.when(at),
        "project": name,
        "type": kind,
        "text": body,
        "_seq": number,
    }


def said(kind: str, raw: str, session: str = "") -> str:
    """A note's text for an event, with its kind in front. A credential hides the whole line."""
    body = ct.words(text.shown(raw, session), 400)
    if body is None:
        raise ct.Unusable("text")
    return body if body == ct.REDACTED or not kind else f"{kind}: {body}"


def note_event(seen, ids, note) -> dict:
    words = said(note.type, note.text, note.session)
    return event(seen, note.project, note.seq, ids.usable(note.ref), note.at, "note", words)


def run_event(seen, run) -> dict:
    found = VERDICTS.get(run["result"])
    command = command_of(run["command"])
    if found is None or command is None:
        raise ct.Unusable("test")
    ident = f"t{run['seq']:08d}"
    words = command if command == ct.REDACTED else f"{command} {found[0]}"
    return event(seen, run["project"], run["seq"], ident, run["at"], "test", words)

"""tabstop watch: a live, model-free stream of what the store holds.

Every row is one stored fact, printed once, identified by (kind, session, ref). Watch reads transcripts under its own bounded policy
(one stat per admitted transcript per poll, a single absolute deadline per poll, the hooks' sample mode) and never takes the reader
lock, starts a reader, repairs or rebuilds. Every row is authorized on its own, and again just before each printed batch."""

from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Callable, Iterable

from tabstop_legacy.core import projects, testruns, view as views
from tabstop_legacy.core.projects import EVERYTHING, event_in_scope, is_ignored, is_inside, maybe_holds
from tabstop_legacy.ingest import codex
from tabstop_legacy.store import codex_store
from tabstop_legacy.hooks.claude import imports_root, transcripts_root, walk_transcripts
from tabstop_legacy.render import output as render
from tabstop_legacy.store import db as database

POLL_SECONDS = 2.0
SWEEP_SECONDS = 60.0
DEADLINE_SECONDS = 1.5  # one absolute allowance per poll for discovery, parsing, hashing and waiting for the write lock
SETUP_SECONDS = 1.5
BATCH_BYTES = 1_000_000
STARTUP_ROWS = 20
CHUNK_ROWS = 20
TAG_START = 4
META_WIDTH = 10  # the room a tag ("codex ab12" at most) gets, the same on every row of every batch
KINDS = ("you", "ai", "edits", "test", "note")
GATE_SECONDS = 10.0  # a tool's own gate (Codex's session list) is computed fresh at most this often
SKIPPED_SECONDS = 60.0  # and a line says so when it could not be computed in time for this long
SKIPPED_LINE = "Codex sessions skipped: their index is slow to read"
BUSY_LINE = "store busy (another Tabstop command is updating it); retrying"


@dataclass
class Provider:
    """One source of transcript files to follow. `paths` lists them; `by_folder` says the files sit in a folder named after a project's
    folder, so watch also attributes the folder to exactly one non-ignored project before following it; `admit` (optional) replaces the
    default scope check; `read` (optional) reads one batch of one file and returns a database.Outcome."""

    name: str
    paths: Callable[[], Iterable[Path]]
    by_folder: bool = True
    read: Callable | None = None
    admit: Callable | None = None
    live: Callable | None = None  # (db, deadline) -> the tool's own gate's admissions, each with a `path`, computed fresh or TimeoutError.
    #                               Nothing of it survives the poll; its `read` also gets that poll's admissions by path.


def read_claude(db, path: Path, deadline: float, limit: int):
    """The hooks' read: one batch, checked by samples, strict about what happened."""
    return database.read_batch(db, path, deadline=deadline, mode="sample", strict=True, limit=limit)


def read_codex(db, path: Path, deadline: float, limit: int, fresh: dict):
    """One batch of one Codex rollout, only if this poll's fresh admissions hold it (a session they do not hold is done)."""
    adm = fresh.get(str(path))
    if adm is None:
        return database.Outcome(done=True)
    return codex_store.read_batch(db, adm, deadline=deadline, strict=True, fresh=fresh)


def default_providers() -> list[Provider]:
    """The candidate-provider list: one entry for each tool's transcripts. Codex's are exactly the sessions its reader's gate admits
    (a consented home, the scope, and Codex's own session list), so a rollout that gate would refuse is never listed, statted or opened."""
    return [Provider("claude", lambda: walk_transcripts(transcripts_root()), True),
            Provider("imports", lambda: walk_transcripts(imports_root()), False),
            Provider("codex", None, False, read_codex, live=lambda db, deadline: codex.admissions(db, deadline=deadline))]


@dataclass
class WRow:
    """One row to print. `refs` holds the work rows an `edits` row stands for; `fix` marks a test correction, which is never an identity."""

    kind: str
    session: str
    ref: str
    at: str
    project: str
    text: str = ""
    refs: tuple = ()
    turn: int = 0
    fix: bool = False
    result: str = ""


def moment(at: str):
    parsed = render.parse_time(at)
    return parsed if parsed else datetime.min.replace(tzinfo=timezone.utc)


class Rules:
    """Who may be shown, read fresh from the store each time it is built: the scope, the ignored folders, the script sessions."""

    def __init__(self, db):
        projects.register_scope(db)
        self.scope = database.scope_folders(db)
        self.ignored = database.ignored_paths(db)
        self.scripts = database.script_sessions(db)
        self.places: dict[tuple, bool] = {}

    def place(self, cwd: str, root: str) -> bool:
        key = (cwd, root)
        if key not in self.places:
            self.places[key] = (event_in_scope(cwd or "", self.scope) and not is_ignored(cwd or "", self.ignored)
                                and not is_ignored(root or "", self.ignored))
        return self.places[key]


def first_line(text: str) -> str:
    """The first non-blank line, with each paste shown as a marker, safe for a terminal."""
    for line in render.without_pastes(render.shown(text)).splitlines():
        if line.strip():
            return render.printable(" ".join(line.split()))
    return ""


def cut(text: str, room: int | None) -> str:
    """Cut a line to a width in cells, ending in an ellipsis."""
    if room is None:
        return text if len(text) <= render.SNIPPET_CHARS else text[:render.SNIPPET_CHARS - 1].rstrip() + "…"
    if render.cells(text) <= room:
        return text
    out, used = "", 0
    for char in text:
        if used + render.cells(char) > max(room - 1, 1):
            break
        out, used = out + char, used + render.cells(char)
    return out.rstrip() + "…"


class Stale(Exception):
    """A rebuild happened between choosing rows and printing them."""


class Watcher:
    """Follow the store. `start` prints the last rows, `poll` ingests, finds the rows no one has printed and prints them, `run` loops."""

    def __init__(self, db, project: str = "", everything: bool = False, out: Callable | None = None, style=render.plain, width: int | None = None,
                 clock: Callable | None = None, wait: Callable | None = None, before_emit: Callable | None = None, batch_bytes: int = BATCH_BYTES,
                 poll_seconds: float = POLL_SECONDS, sweep_seconds: float = SWEEP_SECONDS, deadline_seconds: float = DEADLINE_SECONDS,
                 providers: list[Provider] | None = None, name: str = "", root: str = "", off: Callable | None = None):
        self.db = db
        self.off = off or (lambda: "Tabstop is off.")
        self.project = project
        self.everything = everything or not project
        self.out = out or (lambda lines: print("\n".join(lines), flush=True))
        self.style = style
        self.width = width
        self.clock = clock or (lambda: time.monotonic())
        self.wait = wait or (lambda seconds: time.sleep(seconds))
        self.before_emit = before_emit
        self.batch_bytes = batch_bytes
        self.poll_seconds, self.sweep_seconds, self.deadline_seconds = poll_seconds, sweep_seconds, deadline_seconds
        self.providers = providers if providers is not None else default_providers()
        self.errors: list[str] = []
        self.reported: set = set()
        self.discovered: dict[str, tuple] = {}
        self.admitted: dict[str, tuple] = {}
        self.admitted_for = None
        self.handled: dict[str, tuple] = {}
        self.queue: list[str] = []
        self.last_sweep = None
        self.sweep_run = None
        self.walk_key = None
        self.live_turns: dict = {}
        self.live_fresh: dict = {}
        self.emitted: dict[str, set] = {kind: set() for kind in KINDS}
        self.test_results: dict[str, str] = {}
        self.tags: dict[str, str] = {}
        self.used_tags: set[str] = set()
        self.last_project = None
        self.last_day = None
        self.generation = None
        self.signature = None
        self.names: dict[str, str] = {project: name} if project and name else {}
        self.roots: dict[str, str] = {project: root} if project and root else {}

    # ---- ingestion: bounded, separate, nothing else changes ----

    def auth_key(self) -> tuple:
        """What authorizes following a file: the scope, the ignored folders, and the Codex homes the person consented to. When it changes,
        every answer given under the old one is void."""
        return (database.meta_value(self.db, "scope_generation"), tuple(sorted(database.ignored_paths(self.db))),
                tuple(sorted((row["path"], row["home_id"]) for row in codex.consented_homes(self.db))))

    def sweeping(self, key: tuple):
        """Discovery then admission as one resumable walk, yielding after each candidate so the poll's deadline can stop it and the
        next poll can take it up where it stopped. `key` is what authorized it when it began, and what it is stamped with when done."""
        found = {}
        for provider in self.providers:
            if provider.paths:
                for path in provider.paths():
                    found.setdefault(str(path), (Path(path), provider))
                    yield
        self.discovered = found
        yield from self.admitting(key)
        self.last_sweep = self.clock()

    def admitting(self, key: tuple):
        """Decide which discovered files are followed: the scope admits them (decided from the folder's name, so nothing outside is opened),
        and a folder must belong to exactly one project that is not ignored."""
        scope, ignored = database.scope_folders(self.db), database.ignored_paths(self.db)
        folders: dict[str, bool] = {}
        readable: dict[str, bool] = {}
        imports = str(database.imports_dir())
        admitted = {}
        for name_key, (path, provider) in self.discovered.items():
            if provider.admit:
                ok = provider.admit(self.db, path, scope)
            elif is_inside(name_key, imports) or EVERYTHING in scope:
                ok = True
            else:
                name = path.parent.name
                if name not in readable:
                    readable[name] = bool(scope) and maybe_holds(name, scope)
                ok = readable[name]
            if ok and provider.by_folder:
                name = path.parent.name
                if name not in folders:
                    owners = {os.path.realpath(owner) for owner in projects.real_owners(name)}
                    owner = next(iter(owners)) if len(owners) == 1 else ""
                    folders[name] = bool(owner) and not is_ignored(owner, ignored) and not is_ignored(projects.project_root(owner), ignored)
                ok = folders[name]
            if ok:
                admitted[name_key] = (path, provider)
            yield
        self.admitted = admitted
        self.admitted_for = key
        self.handled = {k: sig for k, sig in self.handled.items() if k in admitted}
        self.queue = [k for k in self.queue if k in admitted]

    def live_candidates(self, deadline: float) -> dict[str, tuple]:
        """The files of tools whose own gate is computed fresh: this poll's answer, or nothing. Nothing of an answer is kept for the next
        poll, so a thread deleted from the list or changed in it cannot be followed on a retained row. When the gate runs out of time no
        file of that tool is statted or opened this poll, and it is tried again at the next."""
        out = {}
        self.live_fresh = {}
        for provider in self.providers:
            if not provider.live:
                continue
            turn = self.live_turns.setdefault(provider.name, {"last": None, "since": None, "told": False})
            now = self.clock()
            if turn["last"] is not None and now - turn["last"] < GATE_SECONDS:
                continue
            turn["last"] = now  # the try counts, whether or not it finishes, so a slow index is tried every GATE_SECONDS, not every poll
            try:
                admitted = provider.live(self.db, deadline)
            except TimeoutError:
                if turn["since"] is None:
                    turn["since"] = now
                if now - turn["since"] >= SKIPPED_SECONDS and not turn["told"]:
                    turn["told"] = True
                    self.out([self.style("dim", SKIPPED_LINE)])
                continue
            turn.update(since=None, told=False)
            self.live_fresh[provider.name] = {one.path: one for one in admitted}
            out.update({one.path: (Path(one.path), provider) for one in admitted})
        return out

    def fail(self, key: str, error: Exception | str) -> None:
        """Say once, dim, that a file could not be read. The poll goes on and the file stays pending."""
        text = f"could not read {Path(key).name}: {render.printable(str(error))}"
        self.errors.append(text)
        if (key, text) not in self.reported:
            self.reported.add((key, text))
            self.out([self.style("dim", text)])

    def ingest(self, deadline: float) -> None:
        """Bring the store up to date within the deadline. Revoked candidates are dropped before any stat; then every admitted candidate
        is statted once, and only those that changed (or were left pending) are opened. Pending work goes first, unserved before served."""
        started = self.clock()
        gate_deadline = started + (deadline - started) / 2  # the tools' gates get half the budget, so a gate that finishes still leaves time to read
        key = self.auth_key()
        if self.walk_key is not None and self.walk_key != key:  # what authorizes files changed under a walk: nothing it found may be used
            self.sweep_run, self.walk_key = None, None
        if self.admitted_for != key and self.admitted_for is not None:
            self.admitted, self.admitted_for, self.last_sweep = {}, None, None  # the old list is void until a new walk has admitted again
        if self.sweep_run is None and (self.last_sweep is None or self.clock() - self.last_sweep >= self.sweep_seconds):
            self.sweep_run, self.walk_key = self.sweeping(key), key
        if self.sweep_run is not None:
            for _ in self.sweep_run:  # discovery shares the poll's deadline and picks up in the next poll where it stopped
                if self.clock() >= deadline:
                    break
            else:
                self.sweep_run, self.walk_key = None, None
        candidates = {**self.admitted, **self.live_candidates(gate_deadline)}
        stored = None
        changed: dict[str, tuple] = {}
        for key in candidates:
            try:
                found = os.stat(key)
            except OSError:
                self.handled.pop(key, None)
                continue
            sig = (found.st_ino, found.st_size, found.st_mtime_ns)
            if self.handled.get(key) == sig:
                continue
            if key not in self.queue and key not in self.handled:  # first sight: a hook (or an earlier read) may already hold all of it
                if stored is None:
                    stored = {row[0]: tuple(row)[1:] for row in self.db.execute("SELECT path, inode, seen_size, seen_mtime FROM sources")}
                if stored.get(key) == sig:
                    self.handled[key] = sig
                    continue
            changed[key] = sig
        todo = [key for key in self.queue if key in changed] + [key for key in changed if key not in self.queue]
        left, later = [], []
        for number, key in enumerate(todo):
            if self.clock() >= deadline:
                left = todo[number:]
                break
            path, provider = candidates[key]
            try:
                outcome = self.read_file(provider, path, deadline)
            except Exception as error:
                self.fail(key, error)
                later.append(key)
                continue
            if outcome.busy:  # the store is locked by someone else: skip the rest of this poll
                left = todo[number:]
                break
            if outcome.done:
                self.handled[key] = changed[key]
            elif outcome.error:
                self.handled.pop(key, None)
                self.fail(key, outcome.error)
                later.append(key)
            else:
                later.append(key)
        self.queue = left + later

    def read_file(self, provider: Provider, path: Path, deadline: float):
        """Read one file in batches until it is done, or the budget or the lock says stop. Returns the last Outcome."""
        read = provider.read or read_claude
        while True:
            outcome = read(self.db, path, deadline, self.batch_bytes, *((self.live_fresh[provider.name],) if provider.live else ()))
            if outcome.more and self.clock() < deadline:
                continue
            return outcome

    # ---- rows ----

    def selected(self, project: str) -> bool:
        return self.everything or project == self.project

    def scan(self, rules: Rules) -> dict[str, dict]:
        """Every authorized row the store holds now, by kind and identity. Text is fetched later, for the rows that print."""
        mark = "" if self.everything else " AND project = ?"
        args = () if self.everything else (self.project,)
        found: dict[str, dict] = {kind: {} for kind in ("you", "ai", "work", "test")}
        for row in self.db.execute("SELECT session, ref, project, cwd, root, at, who, turn FROM event_rows WHERE hidden = 0 AND text != '' AND "
                                   "((who = 'you' AND how IN ('typed', 'picked')) OR (who = 'ai' AND how = 'reply'))" + mark, args):
            if row["session"] not in rules.scripts and rules.place(row["cwd"], row["root"]):
                found[row["who"]][(row["session"], row["ref"])] = WRow(row["who"], row["session"], row["ref"], row["at"], row["project"], turn=row["turn"])
        for row in self.db.execute("SELECT session, ref, project, cwd, at, turn FROM work WHERE hidden = 0" + mark, args):
            if row["session"] not in rules.scripts and rules.place(row["cwd"], ""):
                found["work"][(row["session"], row["ref"])] = WRow("edits", row["session"], row["ref"], row["at"], row["project"], turn=row["turn"])
        for row in self.db.execute("SELECT session, ref, project, cwd, root, at FROM test_runs WHERE hidden = 0" + mark, args):
            if row["session"] not in rules.scripts and rules.place(row["cwd"], row["root"]):
                found["test"][(row["session"], row["ref"])] = WRow("test", row["session"], row["ref"], row["at"], row["project"])
        return found

    def note_identities(self, rules: Rules) -> set:
        """The notes whose source message may show. Which project they resolve to is decided only when one is about to print."""
        return {(row["session"], row["ref"]) for row in self.db.execute(
            "SELECT n.session, n.ref, e.cwd, e.root FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
            "WHERE e.hidden = 0 AND n.text != ''") if rules.place(row["cwd"], row["root"]) and row["session"] not in rules.scripts}

    def notes(self, rules: Rules, only: set | None = None) -> dict[tuple, WRow]:
        """The notes to print: the source message must be shown and the project the note resolves to (the view's note resolution, as
        status uses) must be one the user can see. The view is only built when a note identity is new to this watch."""
        known = self.note_identities(rules)
        wanted = {key for key in known if key not in self.emitted["note"]} if only is None else known & only
        if not wanted:
            return {}
        seen = views.view(self.db, datetime.now(timezone.utc))
        self.names.update(seen.names)
        self.roots.update(seen.roots)
        found = {}
        for note in seen.statuses:
            key = (note.session, note.ref)
            if key in wanted and note.status == "standing" and note.project in seen.roots and self.selected(note.project) \
                    and not views.shut_out(seen.roots[note.project], rules.ignored, rules.scope):
                found[key] = WRow("note", note.session, note.ref, note.at, note.project, text=f"{note.ref} {note.type}  {first_line(note.text)}")
        return found

    def group_edits(self, work: list[WRow], by_turn: bool) -> list[WRow]:
        """Edit actions become one `edits +N` row per session (and per turn at startup): a count, never file names."""
        groups: dict[tuple, list[WRow]] = {}
        for row in work:
            groups.setdefault((row.session, row.turn) if by_turn else (row.session,), []).append(row)
        out = []
        for group in groups.values():
            last = max(group, key=lambda row: (moment(row.at), row.ref))
            out.append(WRow("edits", last.session, last.ref, last.at, last.project, f"+{len(group)}", tuple(row.ref for row in group), last.turn))
        return out

    def order(self, rows: list[WRow]) -> list[WRow]:
        return sorted(rows, key=lambda row: (moment(row.at), KINDS.index(row.kind), row.session, row.ref))

    def new_rows(self, startup: bool = False) -> list[WRow]:
        """The authorized rows no one has printed. At startup everything the store holds is marked seen and only the last rows are returned."""
        rules = Rules(self.db)
        found = self.scan(rules)
        fresh = [row for kind in ("you", "ai", "test") for key, row in found[kind].items() if key not in self.emitted[kind]]
        work = [row for key, row in found["work"].items() if key not in self.emitted["edits"]]
        rows = self.order(fresh + self.group_edits(work, startup) + list(self.notes(rules).values()))
        if startup:
            for kind in ("you", "ai", "test"):
                self.emitted[kind] |= set(found[kind])
            self.emitted["edits"] |= set(found["work"])
            self.emitted["note"] |= self.note_identities(rules)
            rows = rows[-STARTUP_ROWS:]
        return rows

    def reseed(self) -> None:
        """A rebuild changed the store under us: what it holds now is marked seen without printing, and only rows new afterwards print."""
        rules = Rules(self.db)
        found = self.scan(rules)
        for kind in ("you", "ai", "test"):
            self.emitted[kind] = set(found[kind])
        self.emitted["edits"] = set(found["work"])
        self.emitted["note"] = self.note_identities(rules)
        for ref in list(self.test_results):
            row = self.db.execute("SELECT result FROM test_runs WHERE ref = ?", (ref,)).fetchone()
            if row:
                self.test_results[ref] = row["result"]

    def corrections(self, rules: Rules) -> list[WRow]:
        """A test already printed whose stored result is now different. The remembered result moves on only when the row prints."""
        rows = []
        for ref, old in list(self.test_results.items()):
            row = self.db.execute("SELECT session, project, cwd, root, result, hidden FROM test_runs WHERE ref = ?", (ref,)).fetchone()
            if not row or row["result"] == old:
                continue
            if row["hidden"] or row["session"] in rules.scripts or not rules.place(row["cwd"], row["root"]) or not self.selected(row["project"]):
                continue
            rows.append(WRow("test", row["session"], ref, datetime.now(timezone.utc).isoformat(), row["project"], fix=True, refs=(old,)))
        return rows

    # ---- revalidation and printing ----

    def verify(self, batch: list[WRow]) -> list[WRow]:
        """Immediately before a batch is written: read scope, ignores, actions and note resolution again, check each row's identity
        again, and keep only the rows that still pass. The text printed is the text as it is now."""
        if database.meta_value(self.db, "rebuild_generation") != self.generation:
            raise Stale  # a rebuild moved the store under a prepared batch: it is dropped whole
        rules = Rules(self.db)
        notes = self.notes(rules, {(row.session, row.ref) for row in batch if row.kind == "note"}) if any(row.kind == "note" for row in batch) else {}
        kept = []
        for row in batch:
            if row.kind in ("you", "ai"):
                found = self.db.execute("SELECT text, hidden, cwd, root, project FROM event_rows WHERE session = ? AND ref = ?", (row.session, row.ref)).fetchone()
                if found and not found["hidden"] and found["text"] and row.session not in rules.scripts and rules.place(found["cwd"], found["root"]) \
                        and self.selected(found["project"]):
                    kept.append(WRow(row.kind, row.session, row.ref, row.at, found["project"], first_line(found["text"])))
            elif row.kind == "edits":
                alive = []
                for ref in row.refs:
                    found = self.db.execute("SELECT hidden, cwd, project FROM work WHERE session = ? AND ref = ?", (row.session, ref)).fetchone()
                    if found and not found["hidden"] and row.session not in rules.scripts and rules.place(found["cwd"], "") and self.selected(found["project"]):
                        alive.append(ref)
                if alive:
                    kept.append(WRow("edits", row.session, row.ref, row.at, row.project, f"+{len(alive)}", tuple(alive)))
            elif row.kind == "test":
                found = self.db.execute("SELECT hidden, cwd, root, project, command, result FROM test_runs WHERE ref = ?", (row.ref,)).fetchone()
                if found and not found["hidden"] and row.session not in rules.scripts and rules.place(found["cwd"], found["root"]) and self.selected(found["project"]):
                    shown = render.printable(testruns.display_command(found["command"]))
                    if row.fix:  # the text is made from the result as it is now; if it is back to what was printed there is nothing to say
                        if found["result"] != row.refs[0]:
                            kept.append(WRow("test", row.session, row.ref, row.at, found["project"], fix=True, refs=row.refs, result=found["result"],
                                             text=f"{shown}  now {testruns.label(found['result'], found['command'])} (was {testruns.label(row.refs[0], found['command'])})"))
                    else:
                        kept.append(WRow("test", row.session, row.ref, row.at, found["project"], f"{shown} · {testruns.label(found['result'], found['command'])}"))
            elif row.kind == "note" and (row.session, row.ref) in notes:
                kept.append(notes[(row.session, row.ref)])
        return kept

    def tag(self, session: str) -> str:
        """A session's tag is fixed when its first row prints: its first 4 characters, longer only while another printed tag equals it."""
        if session not in self.tags:
            name = session.rsplit(":", 1)[-1] if session.startswith("codex:") else session  # a Codex session is "codex:<home>:<id>"
            size = TAG_START
            while name[:size] in self.used_tags and size < len(name):
                size += 2
            self.tags[session] = name[:size]
            self.used_tags.add(name[:size])
        return self.tags[session]

    def names_from_view(self) -> None:
        """Project names and roots as every command shows them (a name can need a parent folder to be unique)."""
        seen = views.view(self.db, datetime.now(timezone.utc))
        self.names = {**seen.names, **{key: value for key, value in self.names.items() if key not in seen.names}}
        self.roots = {**seen.roots, **{key: value for key, value in self.roots.items() if key not in seen.roots}}

    def heading(self, project: str) -> str:
        if project not in self.names:
            self.names_from_view()
        name = self.names.get(project) or projects.base_name(self.roots.get(project, "")) or "all projects"
        return render.project_line(name, "", self.style)

    def day_line(self, day) -> str:
        return "  " + self.style("dim", f"{render.WEEKDAYS[day.weekday()]} {day.day} {render.MONTHS[day.month - 1]}")

    def format(self, rows: list[WRow]) -> list[str]:
        """Rows in the signature layout: the time at column 2, the kind word and text at column 14, the session tag dim at the right."""
        tools = {session: (self.db.execute("SELECT tool FROM sources WHERE session = ? LIMIT 1", (session,)).fetchone() or ["claude"])[0]
                 for session in {row.session for row in rows}}
        lines = []
        today = datetime.now().astimezone().date()
        label = "00:00"
        room = render.stop_room(self.width, label)
        roomy = not render.stacked(label, self.width)
        text_w = render.text_room(room, (META_WIDTH,), roomy)[0] if room is not None else None
        for row in rows:
            if row.project != self.last_project and (self.everything or self.last_project is None):
                lines.append(self.heading(row.project))
            self.last_project = row.project
            when = render.parse_time(row.at)
            day = when.astimezone().date() if when else None
            if day and day != self.last_day and (self.last_day is not None or day != today):
                lines.append(self.day_line(day))
            self.last_day = day or self.last_day
            tag = self.tag(row.session)
            meta = render.meta_of(f"codex {tag}" if tools.get(row.session) == "codex" else tag)
            word = row.kind.ljust(6) + " "
            body = word + cut(row.text, None if text_w is None else text_w - len(word))
            lines += render.at_stop(testruns.clock(row.at), [render.Row(body, meta, "dim" if row.kind == "ai" else None)], self.width, self.style,
                                    cols=(META_WIDTH,))
        return lines

    def emit(self, rows: list[WRow]) -> None:
        """Print rows in batches of at most CHUNK_ROWS. Each batch is revalidated just before it is written; a row that fails is dropped."""
        for start in range(0, len(rows), CHUNK_ROWS):
            chunk = rows[start:start + CHUNK_ROWS]
            if self.before_emit:
                self.before_emit(chunk)
            try:
                kept = self.verify(chunk)
            except Stale:
                self.generation = database.meta_value(self.db, "rebuild_generation")
                self.reseed()
                return
            if not kept:
                continue
            self.out(self.format(kept))
            for row in kept:
                if row.fix:
                    self.test_results[row.ref] = row.result
                    continue
                if row.kind == "edits":
                    self.emitted["edits"] |= {(row.session, ref) for ref in row.refs}
                    continue
                self.emitted[row.kind].add((row.session, row.ref))
                if row.kind == "test":
                    found = self.db.execute("SELECT result FROM test_runs WHERE ref = ?", (row.ref,)).fetchone()
                    self.test_results[row.ref] = found["result"] if found else ""

    # ---- the loop ----

    def left_scope(self) -> bool:
        if self.everything:
            return False
        root = self.roots.get(self.project)
        return root is not None and views.shut_out(root, database.ignored_paths(self.db), database.scope_folders(self.db))

    def state(self) -> tuple:
        """What other connections and this one have committed so far: when it has not moved, there is nothing new to look for."""
        return self.db.execute("PRAGMA data_version").fetchone()[0], self.db.total_changes

    def start(self) -> None:
        """Print the heading, ingest once under the poll's budget, then show the last rows and mark everything older as seen."""
        self.ingest(self.clock() + self.deadline_seconds)
        self.names_from_view()
        if not self.everything:
            self.last_project = self.project
            self.out([self.heading(self.project)])
        self.generation = database.meta_value(self.db, "rebuild_generation")
        self.signature = self.state()
        self.emit(self.new_rows(startup=True))
        name = "every project" if self.everything else (self.names.get(self.project) or projects.base_name(self.roots.get(self.project, "")))
        self.out([render.fitted(self.style("dim", render.printable(f"watching {name} · new activity appears here · Ctrl-C to stop")), self.width)])

    def poll(self) -> bool:
        """One round: ingest within the budget, then print what is new. False when the single project left the scope."""
        self.ingest(self.clock() + self.deadline_seconds)
        if self.left_scope():
            name = self.names.get(self.project) or projects.base_name(self.roots.get(self.project, ""))
            self.out([self.style("dim", render.printable(f"Tabstop is no longer reading {name}."))])
            return False
        if not database.scope_folders(self.db):  # the last project was turned off: say so once and end, as a start with nothing on does
            self.out([self.off()])
            return False
        before = self.state()
        if before == self.signature:
            return True
        self.signature = before
        generation = database.meta_value(self.db, "rebuild_generation")
        if generation != self.generation:
            self.generation = generation
            self.reseed()
            return True
        self.emit(self.order(self.corrections(Rules(self.db)) + self.new_rows()))
        return True

    def run(self, polls: int | None = None) -> int:
        try:
            self.start()
            count = 0
            while polls is None or count < polls:
                self.wait(self.poll_seconds)
                count += 1
                if not self.poll():
                    break
        except KeyboardInterrupt:
            pass
        return 0


def command(options, fail, style, width, off) -> None:
    """`tabstop watch`: open the store under a startup deadline (a busy store is retried, with one dim line), choose the project, and
    follow it. Dispatched before run()'s ordinary full reads, which watch never does."""
    out = lambda lines: print("\n".join(lines), flush=True)
    said = False
    db = None
    try:
        while db is None:
            try:
                db = database.connect(wait=SETUP_SECONDS, deadline=time.monotonic() + SETUP_SECONDS)
            except sqlite3.OperationalError as error:
                if not database.is_busy(error):
                    raise
                if not said:
                    said = True
                    out([style("dim", BUSY_LINE)])
                time.sleep(POLL_SECONDS)
        db.execute("PRAGMA busy_timeout = 2000")
        if not database.scope_folders(db):
            print(off())
            return
        project, name, root = "", "", ""
        if not options.every_project:
            seen = views.view(db, datetime.now(timezone.utc))
            if options.project:
                project, matches = views.resolve(db, seen, options.project)
                if matches:
                    fail(f"{len(matches)} folders are named {options.project}: {', '.join(matches)}", f"Run it again with one of those names, like: tabstop watch {matches[0]}")
                if not project:
                    fail(f"no notes or messages for {options.project} yet", "See your projects with: tabstop")
                name, root = seen.names.get(project, ""), seen.roots.get(project, "")
            else:
                root = projects.attribute(os.getcwd())
                project = projects.project_id(root)
                if not root or views.shut_out(root, database.ignored_paths(db), database.scope_folders(db)):
                    fail("this folder is not a Tabstop project", "See your projects with: tabstop")
                name = seen.names.get(project) or projects.base_name(root)
        try:
            Watcher(db, project, options.every_project, out, style, width, name=name, root=root, off=off).run()
        except BrokenPipeError:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except KeyboardInterrupt:
        pass
    finally:
        if db is not None:
            db.close()

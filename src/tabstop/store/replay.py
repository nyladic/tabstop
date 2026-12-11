"""File older notes by what their original turns worked on, when the owner asks for it.

A preview reads the transcripts that may still be read, and Git history, and writes nothing to the
store. It stages what it found beside the store under a token. Apply works the same thing out
again and changes the notes only when the answer and everything it rested on are the same.
"""

import hashlib
import json
import os
import re
import secrets
import sqlite3
from pathlib import Path

from tabstop.core import gitrun, isotime, projects
from tabstop.core.safeopen import LinkedFile
from tabstop.core.slim import dataclass, field

from . import attribution, privacy, resolution
from .errors import Refused
from .scope import ignored_paths, readable, scope_folders
from .sources import source_file
from .transactions import writing

STALE = "the preview is out of date, run tabstop attribution preview again"
GIT_SECONDS = 10
LITERAL = ":(literal)"  # git's own mark for a path that is not a pattern
WHY = {  # the attribution rule a note is filed by, in words
    "tag": "the project it names",
    "path": "the files its turn worked on",
    "start_folder": "the folder its session started in",
}

NO_SOURCE = "its transcript is gone"
NOT_ALLOWED = "its transcript or turn may not be read"
NO_TURN = "its turn was not found"
NO_HISTORY = "Git does not show its files were tracked before the turn"
NO_PROJECT = "no project could be determined"
BAD_TAG = "its tag names no one known project"


@dataclass
class Found:
    """What one older note's turn says about it."""

    key: tuple
    ref: str
    status: str  # unchanged, proposed, missing, excluded or unresolved
    reason: str = ""
    provenance: str = ""
    projects: list[str] = field(default_factory=list)
    turn: int = -1
    evidence: list[list] = field(default_factory=list)  # (key, kind, project, worktree, root)


class Replay:
    """One look at every older note, with what it rested on, so a second look can be compared."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.watch = privacy.exclusions(db)
        self.aliases = resolution.aliases(db)
        self.authorized = set(resolution.visible_paths(db).values())
        self.files: dict[str, str] = {}
        self.marks: dict[str, tuple] = {}
        self.bounds: dict[str, list[tuple]] = {}  # the turns of each session, with their start
        self.histories: dict[tuple[str, str, str], bool] = {}
        self.found = [one for session in self.sessions() for one in self.session(*session)]

    def sessions(self) -> list[tuple]:
        """The older notes of each session, and its transcript when one is known."""
        rows = self.db.execute(
            "SELECT n.*, e.byte FROM note_rows n "
            "JOIN note_attribution a USING (session, event_ref, position) "
            "LEFT JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
            "WHERE a.state = 'legacy' AND n.text != '' "
            "ORDER BY n.session, n.event_ref, n.position"
        ).fetchall()
        grouped: dict[str, list] = {}
        for row in rows:
            grouped.setdefault(row["session"], []).append(row)
        return [(notes, self.source(session)) for session, notes in grouped.items()]

    def source(self, session: str):
        return self.db.execute(
            "SELECT path, tool, folder FROM sources WHERE session = ? ORDER BY path LIMIT 1",
            (session,),
        ).fetchone()

    def session(self, notes: list, source) -> list[Found]:
        def all_are(status, reason):
            return [Found(key_of(row), row["ref"], status, reason) for row in notes]

        if source is None or not os.path.isfile(source["path"]):
            return all_are("missing", NO_SOURCE)
        path, folder = Path(source["path"]), source["folder"]
        if not readable(self.db, path) or projects.is_ignored(
            os.path.realpath(folder) if folder else "", list(ignored_paths(self.db))
        ):
            return all_are("excluded", NOT_ALLOWED)
        try:
            turns = self.turns(path, source["tool"])
        except (OSError, LinkedFile):
            return all_are("missing", NO_SOURCE)
        start = resolution.start_project(self.db, folder)
        self.bounds[notes[0]["session"]] = [
            (turn.byte, start, "suppressed" if turn.private else "settled") for turn in turns
        ]
        return [self.note(row, turns, source["tool"], start) for row in notes]

    def turns(self, path: Path, tool: str) -> list:
        from tabstop.ingest import evidence

        with source_file(path) as file:
            size = os.fstat(file.fileno()).st_size
            self.marks[str(path)] = mark(str(path))
            digest = hashlib.sha256()
            file.seek(0)
            left = size
            while left and (chunk := file.read(min(left, 1 << 20))):
                digest.update(chunk)
                left -= len(chunk)
            self.files[str(path)] = f"{size}:{digest.hexdigest()}"
            return evidence.scan(file, tool, 0, size, complete=True, watch=self.watch).turns

    def note(self, row, turns, tool: str, start: str) -> Found:
        found = Found(key_of(row), row["ref"], "unchanged")
        turn = next(
            (t for t in turns if row["byte"] is not None and t.byte <= row["byte"] < t.end), None
        )
        if turn is None:
            found.status, found.reason = "missing", NO_TURN
            return found
        if turn.private:
            found.status, found.reason = "excluded", NOT_ALLOWED
            return found
        found.turn = turn.byte
        unusable = self.gather(found, turn, tool)
        paths = {one[2] for one in found.evidence}
        if not row["named"] and not paths and unusable:
            found.reason = NO_HISTORY
            return found
        chosen, provenance, problem = attribution.choose(
            row["named"], self.aliases, self.authorized, paths, start
        )
        if row["named"] and not chosen:
            found.status, found.reason, found.evidence = "unresolved", BAD_TAG, []
            return found
        if problem or not chosen:
            found.reason = NO_PROJECT
            return found
        found.projects, found.provenance, found.status = sorted(chosen), provenance, "proposed"
        return found

    def gather(self, found: Found, turn, tool: str) -> int:
        """Keep the turn's paths that Git shows belonged to a project then. Returns how many could
        not be shown."""
        unusable = 0
        for operand in turn.operands:
            kind = operand.kind
            if operand.command and not turn.outcomes.get(operand.call):
                continue
            if kind == "attempted_change" and turn.outcomes.get(operand.call):
                kind = "successful_change"
            place = resolution.resolve_path(self.db, operand.path)
            if place is None or not self.tracked(place.worktree_root, operand.path, turn.at):
                unusable += 1
                continue
            found.evidence.append(
                [operand.key(tool), kind, place.project, place.worktree_root, place.project_root]
            )
        return unusable

    def tracked(self, root: str, path: str, at: str) -> bool:
        """Whether Git shows this exact path in a commit dated strictly before the turn."""
        asked = (root, path, at)
        if asked not in self.histories:
            self.histories[asked] = self.history(root, path, at)
        return self.histories[asked]

    def history(self, root: str, path: str, at: str) -> bool:
        try:
            when = isotime.parse(at)
            relative = os.path.relpath(resolution.physical_path(path), root)
            done = gitrun.run(
                root, "log", "--format=%ct", "--", LITERAL + relative, timeout=GIT_SECONDS
            )
        except (ValueError, OSError, gitrun.subprocess.SubprocessError):
            return False
        if when.tzinfo is None:
            return False
        turn = when.timestamp()
        return any(int(line) < turn for line in done.stdout.split() if line.isdigit())

    def rests_on(self) -> str:
        """A digest of the answer and of everything that could change it."""
        told = [
            stored(self.db),
            sorted(self.files.items()),
            sorted([*asked, answer] for asked, answer in self.histories.items()),
            [vars_of(one) for one in self.found],
        ]
        return digest_of(told)


def stored(db: sqlite3.Connection) -> list:
    """What the store holds that the answer depends on."""
    return [
        *(
            [list(row) for row in db.execute(statement)]
            for statement in (
                "SELECT session, event_ref, position, ref, project, named, text FROM note_rows "
                "ORDER BY session, event_ref, position",
                "SELECT * FROM note_attribution ORDER BY session, event_ref, position",
                "SELECT * FROM note_projects ORDER BY session, event_ref, position, project",
                "SELECT path, project FROM project_paths ORDER BY path",
            )
        ),
        sorted(scope_folders(db)),
        sorted(ignored_paths(db)),
    ]


def digest_of(told: list) -> str:
    return hashlib.sha256(json.dumps(told).encode("utf-8", "surrogatepass")).hexdigest()


def mark(path: str) -> tuple:
    """A file as it is now, or nothing when it is gone."""
    try:
        stat = os.stat(path)
    except OSError:
        return ()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def vars_of(one: Found) -> list:
    return [
        list(one.key),
        one.status,
        one.reason,
        one.provenance,
        one.projects,
        one.turn,
        one.evidence,
    ]


def key_of(row) -> tuple:
    return row["session"], row["event_ref"], row["position"]


def staged_path(db: sqlite3.Connection, token: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise Refused(STALE)
    store = Path(db.execute("PRAGMA database_list").fetchone()[2]).resolve()
    return store.parent / (store.name + ".attribution-staging") / (token + ".json")


def preview(db: sqlite3.Connection) -> tuple[list[Found], str]:
    """What each older note would become, and the token that applies exactly that."""
    look = Replay(db)
    token = secrets.token_hex(32)
    file = staged_path(db, token)
    file.parent.mkdir(mode=0o700, exist_ok=True)
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump({"digest": look.rests_on()}, out)
    return look.found, token


def apply(db: sqlite3.Connection, token: str) -> int:
    """Make the reviewed changes, all or none. Returns how many notes changed."""
    file = staged_path(db, token)
    try:
        staged = json.loads(file.read_text())["digest"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused(STALE) from error
    look = Replay(db)  # read before the lock, so no hook waits for it
    before = stored(db)
    if look.rests_on() != staged:
        raise Refused(STALE)
    with writing(db):
        if stored(db) != before or any(mark(path) != was for path, was in look.marks.items()):
            raise Refused(STALE)
        changed = [one for one in look.found if one.status in ("proposed", "unresolved")]
        for one in changed:
            change(db, one)
        # every turn of the conversation, so a folder ignored later finds where each one ends
        for session in {one.key[0] for one in changed}:
            db.executemany(
                "INSERT OR IGNORE INTO attribution_turns VALUES (?, ?, ?, ?)",
                [(session, *bound) for bound in look.bounds.get(session, ())],
            )
    file.unlink(missing_ok=True)
    return len(changed)


def change(db: sqlite3.Connection, one: Found) -> None:
    where = "session = ? AND event_ref = ? AND position = ?"
    attribution.remember_projects(db, one.key)
    db.execute(f"DELETE FROM note_projects WHERE {where}", one.key)
    db.execute(
        f"UPDATE note_attribution SET state = ?, cross_project = ? WHERE {where}",
        ("resolved" if one.projects else "unresolved", int(len(one.projects) > 1), *one.key),
    )
    db.executemany(
        "INSERT INTO note_projects VALUES (?, ?, ?, ?, ?)",
        [(*one.key, project, one.provenance) for project in one.projects],
    )
    db.execute("INSERT OR REPLACE INTO note_turns VALUES (?, ?, ?, ?)", (*one.key, one.turn))
    for key, kind, project, worktree, root in one.evidence:
        db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (root, project)
        )
        db.execute(
            "INSERT OR IGNORE INTO turn_evidence VALUES (?, ?, ?, ?, ?, ?)",
            (one.key[0], one.turn, key, kind, project, worktree),
        )

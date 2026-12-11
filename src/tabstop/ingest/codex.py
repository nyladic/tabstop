"""Read Codex CLI sessions: Codex's own list of sessions decides which rollout files may be opened,
and only the person's words and the agent's replies are kept. No model.

Tabstop will not read sessions from projects the person did not turn on. Codex's session list
(state_N.sqlite) is trusted admission metadata; it is read through a deny-by-default authorizer, and
every rollout is opened only after its row is admitted.
"""

import hashlib
import os
import re
import shlex
import sqlite3
import stat
import sys
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from tabstop.core import jsontext, textclean
from tabstop.core.projects import EVERYTHING, event_in_scope, locate
from tabstop.ingest import codextools, runscan
from tabstop.ingest.transcript import Event, OutOfTime, is_automated, without_footer

ROLLOUT = re.compile(
    r"^rollout-.*-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$"
)
STATE_DB = re.compile(r"state_(\d+)\.sqlite")
INJECTED = ("<environment_context", "<user_instructions", "<turn_aborted", "# AGENTS.md")
COLUMNS = ("id", "rollout_path", "cwd", "originator", "source", "archived")
CHUNK = 1 << 20  # a record is read in pieces this long, so a huge one cannot pass the deadline
CAP = 16 << 20  # the longest record the scanner holds; a longer one is drained without being kept
FIRST = 1 << 20  # the first record is at most this long, newline included
AUTH_LOG = None  # a test sets a list to see every request the authorizer answers


def default_home() -> str:
    """Codex's own folder, which the person can move."""
    return (
        os.environ.get("TABSTOP_CODEX_HOME")
        or os.environ.get("CODEX_HOME")
        or str(Path.home() / ".codex")
    )


def found_hint() -> bool:
    """The only look at a home nobody turned on: one question about whether the default has
    sessions.
    """
    return os.path.isdir(os.path.join(default_home(), "sessions"))


def is_rollout(path) -> bool:
    """Say, from the file's name alone, whether it is named like a Codex rollout.

    Claude's transcripts are <uuid>.jsonl, so never.
    """
    return bool(ROLLOUT.match(os.path.basename(os.fspath(path))))


def register_home(db: sqlite3.Connection, path: str | None = None) -> str:
    """Record the person's consent to read one Codex home.

    The path is made real once, here, and the home keeps its ID for good.
    """
    from tabstop.store import scope as store_scope

    home = os.path.realpath(path or default_home())
    row = db.execute("SELECT home_id FROM codex_homes WHERE path = ?", (home,)).fetchone()
    home_id = row[0] if row else uuid.uuid4().hex[:16]
    db.execute(
        "INSERT INTO codex_homes (path, home_id, consented) VALUES (?, ?, 1) "
        "ON CONFLICT(path) DO UPDATE SET consented = 1",
        (home, home_id),
    )
    store_scope.bump_scope(db)
    return home_id


def unregister_home(db: sqlite3.Connection, path: str | None = None) -> None:
    """Withdraw consent.

    The row, and with it the home's ID, stays; so does everything already stored.
    """
    from tabstop.store import scope as store_scope

    home = path or default_home()
    db.execute(
        "UPDATE codex_homes SET consented = 0 WHERE path = ? OR path = ?",
        (home, os.path.realpath(home)),
    )
    store_scope.bump_scope(db)


def consented_homes(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT path, home_id FROM codex_homes WHERE consented = 1 ORDER BY path"
    ).fetchall()


def authorize(action, first, second, name, source):
    """Deny everything except reading the six columns of threads we need, the names in
    sqlite_master, and the columns of threads.
    """
    if AUTH_LOG is not None:
        AUTH_LOG.append((action, first, second, name, source))
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and name == "main":
        if first == "threads" and second in COLUMNS:
            return sqlite3.SQLITE_OK
        if first in ("sqlite_master", "sqlite_schema") and second in ("type", "name"):
            return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and first == "table_info" and second == "threads":
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def open_index(path: str) -> sqlite3.Connection:
    """Open the session list read-only, with extensions off and a short wait, and the authorizer in
    place before anything is asked.
    """
    conn = sqlite3.connect(
        Path(path).as_uri() + "?mode=ro", uri=True, timeout=0.25, isolation_level=None
    )
    try:
        if hasattr(conn, "enable_load_extension"):
            conn.enable_load_extension(False)
        conn.set_authorizer(authorize)
    except BaseException:
        conn.close()
        raise
    return conn


def inside(path: str, folder: str) -> bool:
    """Whether a path is under a folder, by whole components, with the case rule of the platform."""
    base = folder.rstrip("/") + "/"
    if sys.platform == "darwin":
        return path.casefold().startswith(base.casefold())
    return path.startswith(base)


def index_chunks(home: str, size: int = 200):
    """The rows of the highest state_N.sqlite of a home, a chunk at a time, so a caller with a
    deadline can stop between chunks. The first thing yielded is None when the list cannot be
    used for any reason. No other file is tried.
    """
    conn = None
    try:
        with os.scandir(home) as entries:
            found = [
                (int(match[1]), entry.name)
                for entry in entries
                if (match := STATE_DB.fullmatch(entry.name))
            ]
        if not found:
            yield None
            return
        path = os.path.join(home, max(found)[1])
        if not stat.S_ISREG(os.lstat(path).st_mode) or not inside(os.path.realpath(path), home):
            yield None
            return
        conn = open_index(path)
        kind = conn.execute("SELECT type FROM sqlite_master WHERE name = 'threads'").fetchone()
        if (
            not kind
            or kind[0] != "table"
            or not set(COLUMNS)
            <= {column[1] for column in conn.execute("PRAGMA table_info(threads)")}
        ):
            yield None
            return
        cursor = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM threads")
        while True:
            rows = cursor.fetchmany(size)
            if not rows:
                return
            yield rows
    except (OSError, sqlite3.Error):
        yield None
    finally:
        if conn is not None:
            conn.close()


def valid_cwd(value) -> bool:
    """One test for a folder, wherever it comes from: a string, absolute in POSIX terms, with no
    NUL.
    """
    return isinstance(value, str) and value.startswith("/") and "\0" not in value


@dataclass(frozen=True)
class Admission:
    """A session the person's scope admits, as the session list described it at admission."""

    home: str
    home_id: str
    id: str
    path: str
    cwd: str
    originator: str
    subagent: bool = False
    parent: str = ""

    @property
    def session(self) -> str:
        return f"codex:{self.home_id}:{self.id}"


def is_regular(rollout: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(rollout).st_mode)
    except OSError:
        return False


def spawned_by(source) -> str | None:
    """The parent thread of a subagent thread (an empty string when it names none), or None for a
    thread that is not a subagent."""
    if "subagent" not in str(source or ""):
        return None
    try:
        found = jsontext.loads(source)["subagent"]["thread_spawn"]["parent_thread_id"]
    except (ValueError, KeyError, TypeError):
        return ""
    return found if isinstance(found, str) else ""


def folder_in_scope(cwd, scope: list[str]) -> bool:
    return EVERYTHING in scope or event_in_scope(
        cwd, scope, db=None
    )  # db=None: ingest admission has no store snapshot


def scoped_subagent(parent: str | None, folders: dict, scope: list[str]) -> bool:
    """The scoped rule for a subagent thread: a thread that is not one passes, a subagent passes
    only when the folder of its parent thread, where the list gives it, is inside the scope too."""
    if parent is None:
        return True
    where = folders.get(parent)
    return where is None or (valid_cwd(where) and folder_in_scope(where, scope))


def cheap(row, scope: list[str], folders: dict | None = None) -> bool:
    """The checks on a row of the session list that touch nothing on disk."""
    ident, rollout, cwd, _, source, _ = row
    return (
        isinstance(ident, str)
        and isinstance(rollout, str)
        and valid_cwd(cwd)
        and folder_in_scope(cwd, scope)
        and scoped_subagent(spawned_by(source), folders or {}, scope)
        and rollout.startswith("/")
    )


def admit(
    row, home, sessions: str, scope: list[str], folders: dict | None = None
) -> Admission | None:
    """Apply the admission rules to one row of the session list before its rollout is touched in any
    way.
    """
    ident, rollout, cwd, originator, source, _ = row
    if not (isinstance(ident, str) and isinstance(rollout, str) and valid_cwd(cwd)):
        return None
    parent = spawned_by(source)
    if not folder_in_scope(cwd, scope) or not scoped_subagent(parent, folders or {}, scope):
        return None
    if not rollout.startswith("/"):
        return None
    real = os.path.realpath(rollout)
    match = ROLLOUT.match(os.path.basename(real))
    if not inside(real, sessions) or not match or match[1] != ident:
        return None
    if not is_regular(rollout):
        return None
    return Admission(
        home["path"],
        home["home_id"],
        ident,
        real,
        os.path.realpath(cwd),
        str(originator or ""),
        parent is not None,
        parent or "",
    )


# An admission that ran out of time: what it found so far is not an answer.
Incomplete = TimeoutError


def check_time(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise Incomplete("the session list was not read in time")


def admissions(
    db: sqlite3.Connection,
    notes: list[str] | None = None,
    only: str | None = None,
    home_path: str | None = None,
    deadline: float | None = None,
) -> list[Admission]:
    """List every session of every consented home that the scope admits now.

    A home whose list cannot be read adds one line to `notes` and contributes nothing. `only`
    narrows to one session ID, `home_path` to one home. With a deadline (a `time.monotonic()`
    value) the list is read in chunks and checked row by row, and Incomplete is raised when time
    runs out: there is then no partial answer.
    """
    from tabstop.store import scope as store_scope

    scope = store_scope.scope_folders(db)
    found = []
    for home in consented_homes(db):
        if home_path is not None and home["path"] != home_path:
            continue
        check_time(deadline)
        found += home_admissions(home, scope, notes, only, deadline)
    return found


def home_admissions(home, scope, notes, only, deadline) -> list[Admission]:
    sessions = os.path.realpath(os.path.join(home["path"], "sessions"))
    mine, listed = [], []
    for chunk in index_chunks(home["path"]):
        check_time(deadline)
        if chunk is None:
            line = (
                f"Tabstop could not read Codex's session list at {textclean.home(home['path'])}, "
                "so it read no Codex sessions. Fix the path, or run tabstop uninstall --codex."
            )
            if notes is not None and line not in notes:
                notes.append(line)
            return []
        listed += chunk
    folders = {row[0]: row[2] for row in listed}
    for row in listed:
        check_time(deadline)
        if only is not None and row[0] != only:
            continue
        if deadline is None:
            admitted = admit(row, home, sessions, scope, folders)
            if admitted:
                mine.append(admitted)
        elif cheap(row, scope, folders):
            mine.append(row)
    if deadline is None:
        return mine
    # No rollout is looked at until the whole list has been read in time.
    checked = []
    for row in mine:
        check_time(deadline)
        admitted = admit(row, home, sessions, scope, folders)
        if admitted:
            checked.append(admitted)
    return checked


def home_of(db: sqlite3.Connection, path) -> sqlite3.Row | None:
    """The consented home whose sessions folder holds the candidate. Only strings of the candidate
    are compared and nothing on disk is asked about it. A home is known by its stored real path and
    by the spelling the environment selects for it (a link such as ~/.codex), since that is how
    Codex names its files. The platform's case rule applies.
    """
    candidate = os.path.abspath(os.fspath(path))
    chosen = os.path.abspath(default_home())
    for home in consented_homes(db):
        names = [home["path"]]
        if os.path.realpath(chosen) == home["path"]:
            names.append(chosen)  # the selected home's own spelling, resolved once
        if any(inside(candidate, name.rstrip("/") + "/sessions") for name in names):
            return home
    return None


def admission_for(db: sqlite3.Connection, path) -> Admission | None:
    """The admission of one rollout, or None when the lexical gate or the current session list says
    no.
    """
    candidate = os.path.abspath(os.fspath(path))
    match = ROLLOUT.match(os.path.basename(candidate))
    home = home_of(db, candidate) if match else None
    if match is None or home is None:
        return None
    return next(
        (
            one
            for one in admissions(db, only=match[1], home_path=home["path"])
            if one.path == candidate
        ),
        None,
    )


def readable(db: sqlite3.Connection, path) -> bool | None:
    """The Codex gate for readable(): None for a path not named like a rollout (the other rules
    decide), otherwise yes or no, finally.
    """
    if not is_rollout(path):
        return None
    return admission_for(db, path) is not None


def first_record(file, adm: Admission) -> tuple[str, str, str]:
    """Check the rollout's first record against its row.

    ('ok', cwd, originator), ('pending', '', '') or ('reject', reason, ''). Reads nothing but that
    record. A row with no originator says nothing about it, so only that comparison is skipped; the
    session's own originator is returned.
    """
    file.seek(0)
    data = file.readline(FIRST)
    if not data.endswith(b"\n"):
        return (
            ("reject", "unreadable because the first record is too large", "")
            if len(data) >= FIRST
            else ("pending", "", "")
        )
    try:
        entry = jsontext.loads(data)
    except ValueError:
        entry = None
    payload = (
        entry.get("payload")
        if isinstance(entry, dict) and entry.get("type") == "session_meta"
        else None
    )
    if not isinstance(payload, dict):
        return "reject", "unsupported because the first record is not a Codex session_meta", ""
    if payload.get("id") != adm.id:
        return (
            "reject",
            "unreadable because the session_meta id is not the one Codex's session list gives",
            "",
        )
    if not valid_cwd(payload.get("cwd")) or os.path.realpath(payload["cwd"]) != adm.cwd:
        return (
            "reject",
            "unreadable because the session_meta folder is not the one Codex's session list gives",
            "",
        )
    originator = str(payload.get("originator") or "")
    if adm.originator and originator != adm.originator:
        return (
            "reject",
            "unreadable because the session_meta originator is not the one Codex's session "
            "list gives",
            "",
        )
    return "ok", payload["cwd"], originator


def read_line(
    file, start: int, upto: int, cap: int | None = None, deadline: float | None = None
) -> tuple[str, bytes, int]:
    """Read one record from `start`, never past `upto`.

    ('ok', bytes, end); ('oversized', b'', end) when it is longer than `cap` (only `cap` bytes are
    ever held); ('draining', b'', position) when an oversized record has no newline before `upto` or
    the deadline; ('pending', b'', start) when a record within the cap has no newline before `upto`
    yet. A record the deadline cuts short never restarts: what is read of it is dropped as it goes
    and the next batch carries on from where this one stopped.
    """
    cap = CAP if cap is None else cap
    file.seek(start)
    parts, held, position, over = [], 0, start, False
    while position < upto:
        chunk = file.readline(min(CHUNK, upto - position))
        if not chunk:
            break
        position += len(chunk)
        if not over:
            parts.append(chunk)
            held += len(chunk)
            if held > cap:
                over, parts = True, []
        if chunk.endswith(b"\n"):
            return ("oversized", b"", position) if over else ("ok", b"".join(parts), position)
        if over and deadline is not None and time.monotonic() > deadline:
            return "draining", b"", position
    return ("draining", b"", position) if over else ("pending", b"", start)


def drain(file, position: int, upto: int, deadline: float | None) -> tuple[int, bool]:
    """Discard the rest of an oversized record. Returns where it got to and whether it found the
    newline."""
    file.seek(position)
    while position < upto:
        chunk = file.readline(min(CHUNK, upto - position))
        if not chunk:
            break
        position += len(chunk)
        if chunk.endswith(b"\n"):
            return position, True
        if deadline is not None and time.monotonic() > deadline:
            return position, False
    return position, False


@dataclass
class CodexState:
    """What a scan carries from one batch to the next."""

    fmt: str = ""  # '' until the first message line, then 'items' or 'plain' for good
    here: str = ""
    here_valid: bool = False
    turn: int = 0
    root: str = ""
    scripted: bool = False
    session8: str = ""
    draining: bool = False  # the cursor is inside an oversized record that is being skipped


TASKS = {"task_started": "started", "task_complete": "complete", "turn_aborted": "aborted"}


@dataclass
class CodexFacts:
    """What a rollout says about the run itself: its first meta, its task records, its tokens."""

    first_at: str = ""
    last_at: str = ""
    meta: dict = field(default_factory=dict)
    status: str = ""
    status_at: str = ""
    duration_ms: int = 0
    tokens: int | None = None
    last: tuple = ()


def note_run(facts: CodexFacts, entry: dict, first: bool) -> None:
    """Add one record to the run's facts. Only the first session_meta counts, a record that repeats
    the one before it, with the same turn and time, counts once, and anything unreadable is
    skipped."""
    at, payload = entry.get("timestamp"), entry.get("payload")
    if isinstance(at, str) and len(at) >= 19:
        facts.first_at = facts.first_at or at
        facts.last_at = max(facts.last_at, at)
    if not isinstance(payload, dict):
        return
    if entry.get("type") == "session_meta":
        if first and not facts.meta:
            facts.meta = payload
        return
    kind = payload.get("type")
    if entry.get("type") != "event_msg":
        return
    if kind == "token_count":
        used = (payload.get("info") or {}).get("total_token_usage")
        total = used.get("total_tokens") if isinstance(used, dict) else None
        facts.tokens = (
            total if isinstance(total, int) and not isinstance(total, bool) else facts.tokens
        )
    elif kind in TASKS and (kind, payload.get("turn_id"), at) != facts.last:
        facts.last = (kind, payload.get("turn_id"), at)
        facts.status, facts.status_at = TASKS[kind], str(at or "")
        if kind != "task_started":
            facts.duration_ms += millis(payload.get("duration_ms"))


def millis(value) -> int:
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


@dataclass
class CodexScan:
    """What one read of a rollout found, and where the next one carries on."""

    settled: int = 0
    fmt: str = ""
    here: str = ""
    here_valid: bool = False
    turn: int = 0
    root: str = ""
    scripted: bool = False
    session8: str = ""
    draining: bool = False
    skipped: int = 0  # records not read: over the size cap, or holding a NUL byte
    events: list = field(default_factory=list)
    work: list = field(default_factory=list)  # files changed, as Claude's scan lists them
    calls: list = field(default_factory=list)  # test commands run
    results: list = field(default_factory=list)  # what they answered
    unplaced: list = field(default_factory=list)
    runs: runscan.RunFacts = field(default_factory=runscan.RunFacts)  # edits and commits per call
    injected: int = 0
    partial: bool = False
    more: bool = False
    facts: CodexFacts = field(default_factory=CodexFacts)

    def state(self) -> CodexState:
        return CodexState(
            self.fmt,
            self.here,
            self.here_valid,
            self.turn,
            self.root,
            self.scripted,
            self.session8,
            self.draining,
        )


def text_of(content) -> str:
    """The text of an item's content blocks (Codex writes the block type as Text or text)."""
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and isinstance(block.get("text"), str)
        and str(block.get("type", "")).lower() in ("text", "input_text", "output_text")
    ]
    return "\n".join(parts).strip()


def message_of(kind, payload) -> tuple | None:
    """(format, role, item ID, text, phase) when a record is a message in one of the two formats,
    else None.
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("type") == "item_completed":
        item = payload.get("item")
        if isinstance(item, dict) and item.get("type") in ("UserMessage", "AgentMessage"):
            return (
                "items",
                "user" if item["type"] == "UserMessage" else "agent",
                str(item.get("id") or ""),
                text_of(item.get("content")),
                item.get("phase"),
            )
    elif kind == "event_msg" and payload.get("type") in ("user_message", "agent_message"):
        message = payload.get("message")
        return (
            "plain",
            "user" if payload["type"] == "user_message" else "agent",
            "",
            message.strip() if isinstance(message, str) else "",
            payload.get("phase"),
        )
    return None


def enter_folder(scan: CodexScan, payload, where) -> None:
    """Follow a turn_context's folder, or shut `here` when it is doubtful."""
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    scan.here_valid = valid_cwd(cwd)
    if scan.here_valid:
        scan.here, scan.root = where(cwd, scan.root)


def keep_message(scan: CodexScan, kind, payload, at: str, line_start: int) -> None:
    """Add the event a message record makes, when it is the person's words or the agent's reply."""
    found = message_of(kind, payload)
    if found is None:
        return
    fmt, role, ident, text, phase = found
    if not scan.fmt:
        scan.fmt = fmt
    elif fmt != scan.fmt:
        scan.partial = True
        return
    if role == "user":
        if not text:
            return
        if is_automated(text) or text.startswith(INJECTED):
            scan.injected += 1
            return
        scan.turn += 1
        who, how, words = "you", "script" if scan.scripted else "typed", text
    else:
        words = without_footer(text) if phase in (None, "final_answer") else ""
        who, how = "ai", "reply"
    ref = f"cx:{ident}" if fmt == "items" else f"cx:p:{scan.session8}:{line_start}"
    if words and scan.here_valid and (fmt == "plain" or ident):
        scan.events.append(
            Event(ref, who, how, words, at, line_start, scan.here, scan.root, scan.turn)
        )


def scan_codex(  # noqa: PLR0912 (one loop that keeps, skips, drains and counts)
    file,
    start: int,
    upto: int,
    state: CodexState,
    deadline: float | None = None,
    limit: int = 0,
    where=locate,
    skip=(),
) -> CodexScan:
    """Read whole records from `start` up to `upto` (the file's size when the batch began), keeping
    the person's words and the agent's replies. The scanner seeks for itself and never closes the
    file. A doubtful folder shuts `here` until the next valid turn_context, and nothing is kept
    while it is shut. A record over the size cap is skipped and counted, and shuts `here` too. Only
    the folder is kept from records that begin in a stretch of `skip`.
    """
    scan = CodexScan(
        start,
        state.fmt,
        state.here,
        state.here_valid,
        state.turn,
        state.root,
        state.scripted,
        state.session8,
        state.draining,
    )
    offset, lines = start, 0
    if scan.draining:
        offset, done = drain(file, offset, upto, deadline)
        scan.settled, scan.here_valid = offset, False
        if not done:
            return scan
        scan.draining = False
    while offset < upto:
        if limit and offset - start >= limit:
            scan.more = True
            break
        lines += 1
        if deadline is not None and lines % 64 == 0 and time.monotonic() > deadline:
            raise OutOfTime
        kind, data, end = read_line(file, offset, upto, CAP, deadline)
        if kind == "pending":
            break
        if kind in ("draining", "oversized"):
            scan.skipped += 1
            scan.here_valid = False
            scan.draining = kind == "draining"
            scan.settled = offset = end
            if scan.draining:
                break
            continue
        line_start, offset = offset, end
        scan.settled = end
        try:
            entry = jsontext.loads(data)
            if not isinstance(entry, dict):
                raise ValueError("not an object")
        except ValueError:
            scan.here_valid = False
            continue
        payload, at = entry.get("payload"), str(entry.get("timestamp") or "")
        hidden = any(begin <= line_start < stop for begin, stop in skip)
        if not hidden:
            note_run(scan.facts, entry, line_start == 0)
        if entry.get("type") == "turn_context":
            enter_folder(scan, payload, where)
        elif not hidden:
            keep_message(scan, entry.get("type"), payload, at, line_start)
            try:
                codextools.keep(scan, entry, payload, at, line_start, where)
            except ValueError:  # a NUL byte in a path: the record is skipped and counted
                scan.skipped += 1
    return scan


def fingerprint(home_id: str, session_id: str, role: str, text: str) -> str:
    """What an erased Codex message is remembered by: the home, the session, who said it and the
    text, never an offset or an ID.
    """
    body = "\0".join(
        ("codex", home_id, session_id, role, unicodedata.normalize("NFC", text).strip())
    )
    return hashlib.sha256(body.encode()).hexdigest()


def role_of(who: str, how: str) -> str:
    return "script" if how == "script" else who


def outcome(error: str, partial: bool, real: int, injected: int) -> str:
    """What reading a session came to, worked out from the counters kept on its source."""
    if error:
        return "unsupported" if error.startswith("unsupported") else "unreadable"
    if partial:
        return "partial"
    if real > 0:
        return "read"
    return "injected-only" if injected > 0 else "empty"


def _shown_home(path: str) -> str:
    """A Codex home as a command may show it. Escapes and unprintable characters go, a tab
    stays, and a secret in the path is masked before quoting, so the command around it stays
    whole on every surface."""
    from tabstop.core import secrets, textclean

    path = textclean.ESCAPE.sub("", path)
    return secrets.mask("".join(char for char in path if char == "\t" or char.isprintable()))


def resume_hint(db: sqlite3.Connection, session: str) -> str:
    """The command that resumes a session in the tool that wrote it.

    A session in a Codex home that is not the default names it.
    """
    from tabstop.render import phrase

    if not session.startswith("codex:"):
        return phrase.command("claude", "--resume", session)
    _, home_id, ident = session.split(":", 2)
    row = db.execute("SELECT path FROM codex_homes WHERE home_id = ?", (home_id,)).fetchone()
    moved = row and row[0] != os.path.realpath(default_home())
    prefix = f"CODEX_HOME={shlex.quote(_shown_home(row[0]))} " if moved else ""
    return prefix + phrase.command("codex", "resume", ident)

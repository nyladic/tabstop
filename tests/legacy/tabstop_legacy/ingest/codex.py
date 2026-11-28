"""Read Codex CLI sessions: Codex's own list of sessions decides which rollout files may be opened, and only the person's words and the
agent's replies are kept. No model.

Tabstop will not read sessions from projects the person did not turn on. Codex's session list (state_N.sqlite) is trusted admission
metadata; it is read through a deny-by-default authorizer, and every rollout is opened only after its row is admitted."""

from dataclasses import dataclass, field
import hashlib
import json
import os
import re
import shlex
import sqlite3
import stat
import time
import unicodedata
import uuid
from pathlib import Path

from tabstop_legacy.core.projects import EVERYTHING, event_in_scope, locate
from tabstop_legacy.ingest.transcript import Event, OutOfTime, is_automated, without_footer

ROLLOUT = re.compile(r"^rollout-.*-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")
STATE_DB = re.compile(r"state_(\d+)\.sqlite")
INJECTED = ("<environment_context", "<user_instructions", "<turn_aborted", "# AGENTS.md")
COLUMNS = ("id", "rollout_path", "cwd", "originator", "source", "archived")
CAP = 4 << 20  # the longest record the scanner holds; a longer one is drained without being kept
CHUNK = 1 << 20
FIRST = 1 << 20  # the first record is at most this long, newline included
AUTH_LOG = None  # a test sets a list to see every request the authorizer answers


def default_home() -> str:
    """Codex's own folder, which the person can move."""
    return os.environ.get("TABSTOP_CODEX_HOME") or os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")


def found_hint() -> bool:
    """The only look at a home nobody turned on: one question about whether the default has sessions."""
    return os.path.isdir(os.path.join(default_home(), "sessions"))


def is_rollout(path) -> bool:
    """Say, from the file's name alone, whether it is named like a Codex rollout. Claude's transcripts are <uuid>.jsonl, so never."""
    return bool(ROLLOUT.match(os.path.basename(os.fspath(path))))


# -- homes: where the person said Codex may be read ------------------------------------------------------------------

def register_home(db: sqlite3.Connection, path: str | None = None) -> str:
    """Record the person's consent to read one Codex home. The path is made real once, here, and the home keeps its ID for good."""
    from tabstop_legacy.store import db as database
    home = os.path.realpath(path or default_home())
    row = db.execute("SELECT home_id FROM codex_homes WHERE path = ?", (home,)).fetchone()
    home_id = row[0] if row else uuid.uuid4().hex[:16]
    db.execute("INSERT INTO codex_homes (path, home_id, consented) VALUES (?, ?, 1) ON CONFLICT(path) DO UPDATE SET consented = 1", (home, home_id))
    database.bump_scope(db)
    return home_id


def unregister_home(db: sqlite3.Connection, path: str | None = None) -> None:
    """Withdraw consent. The row, and with it the home's ID, stays; so does everything already stored."""
    from tabstop_legacy.store import db as database
    home = path or default_home()
    db.execute("UPDATE codex_homes SET consented = 0 WHERE path = ? OR path = ?", (home, os.path.realpath(home)))
    database.bump_scope(db)


def consented_homes(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute("SELECT path, home_id FROM codex_homes WHERE consented = 1 ORDER BY path").fetchall()


# -- the session list ------------------------------------------------------------------------------------------------

def authorize(action, first, second, name, source):
    """Deny everything except reading the six columns of threads we need, the names in sqlite_master, and the columns of threads."""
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
    """Open the session list read-only, with extensions off and a short wait, and the authorizer in place before anything is asked."""
    conn = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=0.25, isolation_level=None)
    try:
        if hasattr(conn, "enable_load_extension"):
            conn.enable_load_extension(False)
        conn.set_authorizer(authorize)
    except BaseException:
        conn.close()
        raise
    return conn


def inside(path: str, folder: str) -> bool:
    return path.startswith(folder.rstrip("/") + "/")


def index_chunks(home: str, size: int = 200):
    """The rows of the highest state_N.sqlite of a home, a chunk at a time, so a caller with a deadline can stop between chunks. The
    first thing yielded is None when the list cannot be used for any reason. No other file is tried."""
    conn = None
    try:
        with os.scandir(home) as entries:
            found = [(int(match[1]), entry.name) for entry in entries if (match := STATE_DB.fullmatch(entry.name))]
        if not found:
            yield None
            return
        path = os.path.join(home, max(found)[1])
        if not stat.S_ISREG(os.lstat(path).st_mode) or not inside(os.path.realpath(path), home):
            yield None
            return
        conn = open_index(path)
        kind = conn.execute("SELECT type FROM sqlite_master WHERE name = 'threads'").fetchone()
        if not kind or kind[0] != "table" or not set(COLUMNS) <= {column[1] for column in conn.execute("PRAGMA table_info(threads)")}:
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
    """One test for a folder, wherever it comes from: a string, absolute in POSIX terms, with no NUL."""
    return isinstance(value, str) and value.startswith("/") and "\0" not in value


@dataclass(frozen=True)
class Admission:
    """A session the person's scope admits, as the session list described it when it was admitted."""

    home: str
    home_id: str
    id: str
    path: str
    cwd: str
    originator: str

    @property
    def session(self) -> str:
        return f"codex:{self.home_id}:{self.id}"


def is_regular(rollout: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(rollout).st_mode)
    except OSError:
        return False


def cheap(row, scope: list[str]) -> bool:
    """The checks on a row of the session list that touch nothing on disk."""
    ident, rollout, cwd, _, source, _ = row
    return (isinstance(ident, str) and isinstance(rollout, str) and valid_cwd(cwd) and (EVERYTHING in scope or event_in_scope(cwd, scope))
            and "subagent" not in str(source or "") and rollout.startswith("/"))


def admit(row, home, sessions: str, scope: list[str]) -> Admission | None:
    """Apply the admission rules to one row of the session list before its rollout is touched in any way."""
    ident, rollout, cwd, originator, source, _ = row
    if not (isinstance(ident, str) and isinstance(rollout, str) and valid_cwd(cwd)):
        return None
    if not (EVERYTHING in scope or event_in_scope(cwd, scope)):
        return None
    if "subagent" in str(source or "") or not rollout.startswith("/"):
        return None
    real = os.path.realpath(rollout)
    match = ROLLOUT.match(os.path.basename(real))
    if not inside(real, sessions) or not match or match[1] != ident:
        return None
    if not is_regular(rollout):
        return None
    return Admission(home["path"], home["home_id"], ident, real, os.path.realpath(cwd), str(originator or ""))


Incomplete = TimeoutError  # an admission that ran out of time: what it found so far is not an answer and is never used


def check_time(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise Incomplete("the session list was not read in time")


def admissions(db: sqlite3.Connection, notes: list[str] | None = None, only: str | None = None, home_path: str | None = None,
               deadline: float | None = None) -> list[Admission]:
    """Every session of every consented home that the scope admits now. A home whose list cannot be read adds one line to `notes`
    and contributes nothing. `only` narrows to one session ID, `home_path` to one home. With a deadline (a time.monotonic() value) the
    list is read in chunks and checked row by row, and Incomplete is raised when time runs out: there is then no partial answer."""
    from tabstop_legacy.store import db as database
    scope = database.scope_folders(db)
    found = []
    for home in consented_homes(db):
        if home_path is not None and home["path"] != home_path:
            continue
        check_time(deadline)
        sessions = os.path.realpath(os.path.join(home["path"], "sessions"))
        mine = []
        for chunk in index_chunks(home["path"]):
            check_time(deadline)
            if chunk is None:
                mine = None
                line = f"Tabstop could not read Codex's session list at {home['path']}, so it read no Codex sessions."
                if notes is not None and line not in notes:
                    notes.append(line)
                break
            for row in chunk:
                check_time(deadline)
                if only is None or row[0] == only:
                    if deadline is None:
                        admitted = admit(row, home, sessions, scope)
                        if admitted:
                            mine.append(admitted)
                    elif cheap(row, scope):
                        mine.append(row)
        if deadline is not None:  # no rollout is looked at until the whole list has been read in time
            checked = []
            for row in mine or []:
                check_time(deadline)
                admitted = admit(row, home, sessions, scope)
                if admitted:
                    checked.append(admitted)
            mine = checked
        found += mine or []
    return found


def home_of(db: sqlite3.Connection, path) -> sqlite3.Row | None:
    """The consented home whose stored path is a lexical prefix of the candidate, with the candidate under its sessions folder.
    Only strings are compared: nothing on disk is asked."""
    candidate = os.path.abspath(os.fspath(path))
    for home in consented_homes(db):
        if inside(candidate, home["path"].rstrip("/") + "/sessions"):
            return home
    return None


def admission_for(db: sqlite3.Connection, path) -> Admission | None:
    """The admission of one rollout, or None when the lexical gate or the current session list says no."""
    candidate = os.path.abspath(os.fspath(path))
    match = ROLLOUT.match(os.path.basename(candidate))
    home = home_of(db, candidate) if match else None
    if home is None:
        return None
    return next((one for one in admissions(db, only=match[1], home_path=home["path"]) if one.path == candidate), None)


def readable(db: sqlite3.Connection, path) -> bool | None:
    """The Codex gate for readable(): None for a path not named like a rollout (the other rules decide), otherwise yes or no, finally."""
    if not is_rollout(path):
        return None
    return admission_for(db, path) is not None


# -- the first record ------------------------------------------------------------------------------------------------

def first_record(file, adm: Admission) -> tuple[str, str, str]:
    """Check the rollout's first record against its row. ('ok', cwd, originator), ('pending', '', '') or ('reject', reason, ''). Reads nothing
    but that record. A row with no originator says nothing about it, so only that comparison is skipped; the session's own originator is returned."""
    file.seek(0)
    data = file.readline(FIRST)
    if not data.endswith(b"\n"):
        return ("reject", "unreadable: first record too large", "") if len(data) >= FIRST else ("pending", "", "")
    try:
        entry = json.loads(data)
    except ValueError:
        entry = None
    payload = entry.get("payload") if isinstance(entry, dict) and entry.get("type") == "session_meta" else None
    if not isinstance(payload, dict):
        return "reject", "unsupported: the first record is not a Codex session_meta", ""
    if payload.get("id") != adm.id:
        return "reject", "unreadable: the session_meta id is not the one Codex's session list gives", ""
    if not valid_cwd(payload.get("cwd")) or os.path.realpath(payload["cwd"]) != adm.cwd:
        return "reject", "unreadable: the session_meta folder is not the one Codex's session list gives", ""
    originator = str(payload.get("originator") or "")
    if adm.originator and originator != adm.originator:
        return "reject", "unreadable: the session_meta originator is not the one Codex's session list gives", ""
    return "ok", payload["cwd"], originator


# -- reading lines ---------------------------------------------------------------------------------------------------

def read_line(file, start: int, upto: int, cap: int | None = None, deadline: float | None = None) -> tuple[str, bytes, int]:
    """Read one record from `start`, never past `upto`. ('ok', bytes, end); ('oversized', b'', end) when it is longer than `cap`
    (only `cap` bytes are ever held); ('draining', b'', position) when an oversized record has no newline before `upto` or the
    deadline; ('pending', b'', start) when a record within the cap has no newline before `upto` yet."""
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
    """Discard the rest of an oversized record. Returns where it got to and whether it found the newline."""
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
    draining: bool = False
    here: str = ""
    here_valid: bool = False
    turn: int = 0
    root: str = ""
    scripted: bool = False
    session8: str = ""


@dataclass
class CodexScan:
    """What one read of a rollout found, and where the next one carries on."""

    settled: int = 0
    fmt: str = ""
    draining: bool = False
    here: str = ""
    here_valid: bool = False
    turn: int = 0
    root: str = ""
    scripted: bool = False
    session8: str = ""
    events: list = field(default_factory=list)
    injected: int = 0
    skipped_oversized: int = 0
    partial: bool = False
    more: bool = False

    def state(self) -> CodexState:
        return CodexState(self.fmt, self.draining, self.here, self.here_valid, self.turn, self.root, self.scripted, self.session8)


def text_of(content) -> str:
    """The text of an item's content blocks (Codex writes the block type as Text or text)."""
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = [block["text"] for block in content if isinstance(block, dict) and isinstance(block.get("text"), str)
             and str(block.get("type", "")).lower() in ("text", "input_text", "output_text")]
    return "\n".join(parts).strip()


def message_of(kind, payload) -> tuple | None:
    """(format, role, item ID, text, phase) when a record is a message in one of the two formats, else None."""
    if not isinstance(payload, dict):
        return None
    if payload.get("type") == "item_completed":
        item = payload.get("item")
        if isinstance(item, dict) and item.get("type") in ("UserMessage", "AgentMessage"):
            return "items", "user" if item["type"] == "UserMessage" else "agent", str(item.get("id") or ""), text_of(item.get("content")), item.get("phase")
    elif kind == "event_msg" and payload.get("type") in ("user_message", "agent_message"):
        message = payload.get("message")
        return "plain", "user" if payload["type"] == "user_message" else "agent", "", message.strip() if isinstance(message, str) else "", payload.get("phase")
    return None


def scan_codex(file, start: int, upto: int, state: CodexState, deadline: float | None = None, limit: int = 0, where=locate) -> CodexScan:
    """Read whole records from `start` up to `upto` (the file's size when the batch began), keeping the person's words and the agent's
    replies. The scanner seeks for itself and never closes the file. A doubtful folder, or any oversized record, shuts `here` until
    the next valid turn_context, and nothing is kept while it is shut."""
    scan = CodexScan(start, state.fmt, state.draining, state.here, state.here_valid, state.turn, state.root, state.scripted, state.session8)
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
            scan.skipped_oversized += 1
            scan.here_valid = False
            scan.draining = kind == "draining"
            scan.settled = offset = end
            if scan.draining:
                break
            continue
        line_start, offset = offset, end
        scan.settled = end
        try:
            entry = json.loads(data)
            if not isinstance(entry, dict):
                raise ValueError("not an object")
        except ValueError:
            scan.here_valid = False
            continue
        payload, at = entry.get("payload"), str(entry.get("timestamp") or "")
        if entry.get("type") == "turn_context":
            cwd = payload.get("cwd") if isinstance(payload, dict) else None
            if valid_cwd(cwd):
                scan.here, scan.root = where(cwd, scan.root)
                scan.here_valid = True
            else:
                scan.here_valid = False
            continue
        found = message_of(entry.get("type"), payload)
        if found is None:
            continue
        fmt, role, ident, text, phase = found
        if not scan.fmt:
            scan.fmt = fmt
        elif fmt != scan.fmt:
            scan.partial = True
            continue
        if role == "user":
            if not text:
                continue
            if is_automated(text) or text.startswith(INJECTED):
                scan.injected += 1
                continue
            scan.turn += 1
            who, how, words = "you", "script" if scan.scripted else "typed", text
        else:
            who, how, words = "ai", "reply", without_footer(text) if phase in (None, "final_answer") else ""
        ref = f"cx:{ident}" if fmt == "items" else f"cx:p:{scan.session8}:{line_start}"
        if words and scan.here_valid and (fmt == "plain" or ident):
            scan.events.append(Event(ref, who, how, words, at, line_start, scan.here, scan.root, scan.turn))
    return scan


# -- erase fingerprints, outcomes, resume ----------------------------------------------------------------------------

def fingerprint(home_id: str, session_id: str, role: str, text: str) -> str:
    """What an erased Codex message is remembered by: the home, the session, who said it and the text, never an offset or an ID."""
    body = "\0".join(("codex", home_id, session_id, role, unicodedata.normalize("NFC", text).strip()))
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


def resume_hint(db: sqlite3.Connection, session: str) -> str:
    """The command that resumes a session in the tool that wrote it. A session in a Codex home that is not the default names it."""
    if not session.startswith("codex:"):
        return f"claude --resume {session}"
    _, home_id, ident = session.split(":", 2)
    row = db.execute("SELECT path FROM codex_homes WHERE home_id = ?", (home_id,)).fetchone()
    moved = row and row[0] != os.path.realpath(default_home())
    return (f"CODEX_HOME={shlex.quote(row[0])} " if moved else "") + f"codex resume {ident}"

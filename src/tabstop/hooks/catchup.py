"""Catching up on transcripts within a hook's time limit, and the Stop hook."""

import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from tabstop.core import jsontext
from tabstop.core.projects import claude_home
from tabstop.core.safewalk import walk_subagents, walk_transcripts  # noqa: F401 - shared walk
from tabstop.hooks import codex_input, guard
from tabstop.ingest.transcript import OutOfTime
from tabstop.store import (
    connection,
    ingest,
    meta,
    migrations,
    paths,
    reader,
    scope,
    sources,
    transactions,
)

PROMPT_SECONDS = 2

STOP_HARD_SECONDS = 3.5  # and the Stop hook at 5 s


def transcripts_root() -> Path:
    """Use TABSTOP_TRANSCRIPTS when set, so tests never read real sessions."""
    return paths.refuse_real_claude(
        Path(os.environ.get("TABSTOP_TRANSCRIPTS") or claude_home() / "projects")
    )


def imports_root() -> Path:
    """Keep what init kept next to the store, in the form the reader already understands."""
    return paths.default_db_path().parent / "imports"


TAIL_LIMIT = 64 * 1024  # the most unread bytes the prompt hook looks at to decide it may skip them


def tail_state(db, path: Path, session: str, admission=None) -> str:
    """Say what the prompt hook finds unread in this session's transcript. Never raises.

    'none': nothing is unread, the stored identity matches the file. 'prompt': only the one
    plain human prompt line Claude Code just appended, which Stop will store; it creates no note,
    work or test row and nothing this prompt delivers reads it. 'read': anything else, including
    every error; the hook then reads as before. The tail is looked at only for a transcript the
    current admission opens.
    """
    try:
        return _tail_state(db, path, session, admission)
    except OSError:
        return "read"  # the transcript went away, which is no fault
    except (jsontext.BadJSON, OutOfTime):
        return "read"  # an unread line that is cut, or no time left, both expected
    except Exception:
        guard.record_hook_failure("prompt")
        return "read"


def _tail_state(db, path: Path, session: str, admission) -> str:
    seen = os.stat(path)
    row = db.execute(
        "SELECT inode, read_to, seen_size, seen_mtime, current_cwd FROM sources WHERE path = ?",
        (str(path),),
    ).fetchone()
    if row is None:
        return "read"
    if (row["inode"], row["seen_size"], row["seen_mtime"]) == (
        seen.st_ino,
        seen.st_size,
        seen.st_mtime_ns,
    ):
        return "none"
    if not _one_line_appended(row, seen) or not _sole_delivered_source(db, session):
        return "read"
    admission = admission or scope.admit(db, path)
    held = scope.admission_holds(db, path, admission)
    if not (scope.readable(db, path) if held is None else held):
        return "read"
    tail = _unread_tail(db, path, row, seen)
    if tail is None:
        return "read"
    entry = jsontext.loads(tail)
    plain = _plain_prompt(entry) and _follows_stored(db, entry, row, session)
    return "prompt" if plain else "read"


def _one_line_appended(row, seen) -> bool:
    """Tell whether the file only grew past what was read, by no more than the tail limit."""
    start, size = row["read_to"], seen.st_size
    return (
        seen.st_ino == row["inode"]
        and start > 0
        and start == row["seen_size"]
        and 0 < size - start <= TAIL_LIMIT
    )


def _sole_delivered_source(db, session: str) -> bool:
    """Tell whether the session was delivered to before and owns exactly one transcript."""
    if not session or meta.delivered_to(db, session) is None:
        return False
    count = db.execute("SELECT COUNT(*) FROM sources WHERE session = ?", (session,)).fetchone()[0]
    return count == 1


def _unread_tail(db, path: Path, row, seen) -> bytes | None:
    """Return the unread bytes when they are exactly one whole line and the samples still hold."""
    start, size = row["read_to"], seen.st_size
    full = db.execute("SELECT * FROM sources WHERE path = ?", (str(path),)).fetchone()
    with sources.source_file(path) as file:
        # The stored samples still describe the file, as prepare_batch checks.
        if sources.sample_rewritten(full, file, seen, sources.Windows(file)):
            return None
        file.seek(start)
        tail = file.read(size - start + 1)
    if len(tail) != size - start or not tail.endswith(b"\n") or tail.count(b"\n") != 1:
        return None
    return tail


def _plain_prompt(entry) -> bool:
    """Tell whether the entry is one plain human prompt, with no tool result or meta flag."""
    from tabstop.ingest.transcript import block_text, is_automated

    message = entry.get("message") if isinstance(entry, dict) else None
    if (
        not isinstance(message, dict)
        or entry.get("type") != "user"
        or entry.get("turnOrigin") != "human"
        or message.get("role") != "user"
    ):
        return False
    if (
        entry.get("isSidechain")
        or entry.get("isCompactSummary")
        or entry.get("isMeta")
        or "toolUseResult" in entry
    ):
        return False
    content = message.get("content")
    if isinstance(content, list):
        if not content or any(
            not isinstance(block, dict) or block.get("type") not in ("text", "image")
            for block in content
        ):
            return False
    elif not isinstance(content, str):
        return False
    text = block_text(content)
    return bool(text) and not is_automated(text)


def _follows_stored(db, entry: dict, row, session: str) -> bool:
    """Tell whether the prompt is new to the store and later than everything in the session."""
    from tabstop.ingest.transcript import valid_timestamp

    at = valid_timestamp(entry.get("timestamp"))
    if entry.get("cwd") and entry["cwd"] != row["current_cwd"]:
        return False
    last = db.execute(
        "SELECT at, at_key, cwd, hidden FROM event_rows WHERE session = ? "
        "ORDER BY at_key DESC LIMIT 1",  # one index seek (events_session_time)
        (session,),
    ).fetchone()
    # The prompt must be later than everything stored (by the normalized key), and its raw
    # timestamp must not sort below the newest stored one: a project's first-seen time is the raw
    # MIN(at), which routes a note that names the project, so a lower string could change it.
    if (
        not at
        or last is None
        or last["at_key"] is None
        or last["hidden"]
        or last["cwd"] != row["current_cwd"]
    ):
        return False
    if not migrations.time_key(at) > last["at_key"] or not str(entry.get("timestamp")) >= str(
        last["at"]
    ):
        return False
    uuid = entry.get("uuid")
    if not uuid or not isinstance(uuid, str):
        return False
    # A reused ref would record a changed-text problem: ingest as before.
    return not db.execute(
        "SELECT 1 FROM event_rows WHERE session = ? AND ref = ?", (session, uuid)
    ).fetchone()


def read_own(  # noqa: PLR0911 (one return per reason nothing is read)
    db,
    data: dict,
    deadline: float,
    request: dict | None = None,
    skip_tail: bool = False,
    complete: bool = False,
) -> str:
    """Read the new bytes of this session's own transcript and nothing else, stopping at the
    deadline. The file name is the session's identity: a different session_id is recorded as a
    problem and left to the reader. Returns a line to show, or ''. The transcript is admitted
    once here; `request`, when given, receives that admission for the rest of this request.
    """
    transcript = data.get("transcript_path")
    if not transcript and "turn_id" in data and "prompt_id" not in data:
        return ""  # Codex may give no rollout for a session, and says nothing about it every prompt
    if not transcript:
        return (
            "Tabstop was not given this session's transcript path, "
            "so it read nothing from this session."
        )
    path = Path(transcript)
    if codex_input.is_codex(data):
        named = data.get("session_id")
        thread = codex_input.ROLLOUT.match(path.name)[1]  # type: ignore[index]
        if isinstance(named, str) and named not in ("", thread) and not named.startswith("codex:"):
            _record_mismatch(db, data, path, named, deadline)
        codex_input.adapt(db, data)
        return read_codex(db, path, deadline)
    session = data.get("session_id") or path.stem
    if session != path.stem:
        _record_mismatch(db, data, path, session, deadline)
        return ""
    admission = scope.admit(db, path)
    if request is not None:
        request["admission"] = admission
    if not admission.admitted:
        return ""
    if skip_tail and tail_state(db, path, session, admission) != "read":
        return ""  # nothing unread, or only the prompt line Stop will store: no ingest work
    state: dict = {"complete": complete}
    while time.monotonic() < deadline:
        batch = reader.read_batch(
            db, path, deadline=deadline, state=state, mode="sample", admission=admission
        )
        assert isinstance(batch, tuple)  # only a strict read answers with an Outcome
        _, more = batch
        if not more:
            break
    return ""


def read_codex(db, path: Path, deadline: float) -> str:
    """Read the new bytes of this Codex session's rollout, when Codex's own session list and the
    person's choices admit it. Nothing is said for one they do not: it is simply not read."""
    from tabstop.ingest import codex
    from tabstop.store import codex_store

    adm = codex.admission_for(db, path)
    if adm is None:
        return ""
    state: dict = {}
    while time.monotonic() < deadline:
        _, more = codex_store.read_batch(db, adm, deadline=deadline, state=state)
        if not more:
            break
    return ""


def _record_mismatch(db, data: dict, path: Path, session: str, deadline: float) -> None:
    """Record a hook that named a session other than the transcript's own."""
    from tabstop.render import text as render_text

    try:
        transactions.begin(db, deadline)
        ingest.record_problem(
            db,
            path.stem,
            "session-mismatch",
            f"the hook named session {render_text.printable(session)} "
            f"but the transcript is {path.name}, and the file name is the identity",
            datetime.now(timezone.utc).isoformat(),
            src_path=str(path),
            folders=[os.path.realpath(data.get("cwd") or os.getcwd())],
        )
        db.execute("COMMIT")
    except (sqlite3.Error, OutOfTime):
        if db.in_transaction:
            db.execute("ROLLBACK")


def backlog_line(db, active: bool, deadline: float | None = None) -> str:  # noqa: ARG001
    """Say history is still being read, while a reader runs and has not finished.

    The line is generic: it makes no discovery sweep and shows no size and no stored count, since
    either could tell a person about transcripts the scope no longer admits.
    """
    if not active or meta.meta_value(db, "backlog") == 0:
        return ""
    return "Tabstop is reading history in the background, so this may be incomplete."


def stop(stdin: str) -> None:
    """Save this session's new bytes when a reply ends, so a note written now is stored before
    Claude exits. It prints nothing, starts no reader and delivers or acknowledges nothing: the
    prompt and session hooks deliver. Any failure is silent, and a hard watchdog ends the process
    quietly before the install timeout, whatever it is blocked on.
    """
    began = time.monotonic()
    hard = began + STOP_HARD_SECONDS
    dog = threading.Timer(STOP_HARD_SECONDS, lambda: guard.leave(0))
    dog.daemon = True
    try:
        dog.start()
        try:
            deadline = began + PROMPT_SECONDS
            data = jsontext.loads(stdin)
            db = connection.connect(wait=PROMPT_SECONDS, deadline=deadline)
            try:
                guard.limit_queries(db, hard)
                read_own(db, data, deadline, complete=True)
            finally:
                db.close()
        except Exception:
            guard.record_hook_failure("stop")
    finally:
        dog.cancel()  # on every way out

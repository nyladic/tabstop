"""The session-start and prompt hooks, and catching up on transcripts within their time limits."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import sys
import threading
import time

from tabstop_legacy.ingest.transcript import OutOfTime
from tabstop_legacy.store import db as database
from tabstop_legacy.core import projects
from tabstop_legacy.core.projects import claude_home
from tabstop_legacy.ingest import reader
from tabstop_legacy.render import output as render
from tabstop_legacy.core import view as views

HOOK_SECONDS = 5
MAX_OTHER_PROJECTS = 8
NOTE_INSTRUCTION = """\
Tabstop keeps this project's notes between sessions. When something new happens, end the reply with note lines, as the very last lines. One fact per note, in one type:
tabstop state: where the work stands now, only when it changed. It stops being true when the work moves on. Never a choice or its reason
tabstop decided: a choice, plan or date the user made or agreed to, however casually said, because why. It stays true after the work moves on
tabstop rule: a standing constraint: what must always or never be done from now on
tabstop open: something the user wants done later or is only considering (maybe, not sure), with nothing chosen yet. Anything left for later is open, never decided
tabstop done: <id of an open item>, finished or dropped
If a note Tabstop has shown you already says the same thing, write nothing. When a decided, open or rule note changes one, add its id: tabstop decided: what, because why, was: <id>. Use only an ID Tabstop has shown you
Keep each note under 20 words. Two facts are two notes. Keep the one name, number or file that matters.
Write each note as one plain sentence that starts with a capital letter, talks to the user as 'you' and names Claude for what Claude does, e.g.
`tabstop decided: Kite won't be restarted, because you stopped it for good.`
`tabstop rule: Claude asks before every push.`
Record only what the user said or what you did. Say the user chose something only if their own words did. Never write a next step or your own plan: only the user decides what happens next. Nothing new, no line. Never record secrets. Never write a password, token or key in a note.
To look something up, run: tabstop search <words>"""

PROMPT_SECONDS = 2
HOOK_HARD_SECONDS = 11  # Claude Code kills the session hook at 15 s
PROMPT_HARD_SECONDS = 3.5  # and the prompt hook at 5 s
STOP_HARD_SECONDS = 3.5  # and the Stop hook at 5 s
leave = os._exit
PACKAGE = Path(__file__).resolve().parent.parent
LAUNCHER = PACKAGE.parent.parent / "tabstop.py"
SELF = LAUNCHER if LAUNCHER.is_file() else PACKAGE / "__main__.py"


def transcripts_root() -> Path:
    """Use TABSTOP_TRANSCRIPTS when set, so tests never read real sessions."""
    return Path(os.environ.get("TABSTOP_TRANSCRIPTS") or claude_home() / "projects")


def imports_root() -> Path:
    """Keep what init kept next to the store, in the transcript form the reader already understands."""
    return database.default_db_path().parent / "imports"


def walk_transcripts(root: Path):
    """Yield main session files one at a time. Subagents live deeper and are not listed."""
    try:
        folders = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return
    for folder in folders:
        try:
            names = sorted(entry.name for entry in os.scandir(folder.path) if entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False))
        except OSError:
            continue
        for name in names:
            yield Path(folder.path) / name


def walk_subagents(root: Path):
    """Yield the subagent transcripts under a session folder, for the background reader only. Hooks never call this."""
    try:
        folders = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return
    for folder in folders:
        try:
            sessions = sorted(entry.path for entry in os.scandir(folder.path) if entry.is_dir(follow_symlinks=False))
        except OSError:
            continue
        for session in sessions:
            try:
                names = sorted(entry.name for entry in os.scandir(Path(session) / "subagents") if entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False))
            except OSError:
                continue
            for name in names:
                yield Path(session) / "subagents" / name


def read_own(db, data: dict, deadline: float) -> str:
    """Read the new bytes of this session's own transcript and nothing else, stopping at the deadline. The file name is the
    session's identity: a different session_id is recorded as a problem and left to the reader. Returns a line to show, or ''."""
    transcript = data.get("transcript_path")
    if not transcript:
        return "Tabstop was not given this session's transcript path, so it read nothing from this session."
    path = Path(transcript)
    session = data.get("session_id") or path.stem
    if session != path.stem:
        try:
            database.begin(db, deadline)
            database.record_problem(db, path.stem, "session-mismatch",
                                    f"the hook named session {render.printable(session)[:80]} but the transcript is {path.name}; the file name is the identity",
                                    datetime.now(timezone.utc).isoformat())
            db.execute("COMMIT")
        except (sqlite3.Error, OutOfTime):
            if db.in_transaction:
                db.execute("ROLLBACK")
        return ""
    if not database.readable(db, path):
        return ""
    state = {}
    while time.monotonic() < deadline:
        _, more = database.read_batch(db, path, deadline=deadline, state=state, mode="sample")
        if not more:
            break
    return ""


def size_text(count: int) -> str:
    """Say a byte count the way a person reads it."""
    for unit, size in (("GB", 10**9), ("MB", 10**6), ("KB", 10**3)):
        if count >= size:
            return f"{count / size:.1f} {unit}"
    return f"{count} bytes"


def backlog_line(db, active: bool, deadline: float | None = None) -> str:
    """Say history is still being read, while a reader runs and has not finished. Before the reader has counted, a quick
    look at the files gives the size if it fits the time left, and the line says so if it does not."""
    left = database.meta_value(db, "backlog")
    if not active or left == 0:
        return ""
    if left is None:
        found = reader.pending(db, deadline if deadline is not None else time.monotonic() + 0.5)
        left = sum(item[3] for item in found) if found is not None else None
    size = f", {size_text(left)} left" if left is not None else ", size not known yet"
    return f"Tabstop is reading history in the background{size}, so this may be incomplete."


def real_command() -> str:
    """Name this exact program, because a tool's shell may not have tabstop on its path."""
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(SELF))}"


def with_real_command(text: str) -> str:
    """Name the command by its real path, because a session in another folder cannot guess it."""
    return re.sub(r"\btabstop (status|search|init)\b", lambda found: f"{real_command()} {found.group(1)}", text)


def other_projects(db, project: str) -> str:
    """Name the other projects, most recent first."""
    seen = views.view(db, datetime.now(timezone.utc))
    rows = [seen.names[key] for key in views.active_projects(db, seen) if key != project][:MAX_OTHER_PROJECTS]
    if not rows:
        return ""
    return f"Other projects: {', '.join(rows)}. Ask with: tabstop status <name>"


def session_context(db, folder: str, session: str, notice: str = "") -> str:
    """Join the card, the note instruction and anything the reader still owes. An ignored folder gets nothing."""
    cwd = os.path.realpath(folder)
    if projects.is_ignored(cwd, database.ignored_paths(db)):
        return ""
    root = projects.attribute(cwd, database.session_root(db, session))
    if not projects.event_in_scope(cwd, database.scope_folders(db)):
        return ""
    project = projects.project_id(root)
    if not root:
        parts = ["This folder is not a Tabstop project, so there are no notes for it."]
    elif database.has_project(db, project):
        parts = [render.card(db, project)]
    else:
        parts = [f"Tabstop has no notes yet for {projects.base_name(root)}, a project new to it. Each note gets an ID, which is not a commit."]
    if notice:
        parts.append(notice)
    others = other_projects(db, project)
    if others:
        parts.append(others)
    parts.append(NOTE_INSTRUCTION)
    return render.printable_lines(with_real_command("\n".join(parts)))


class Watchdog:
    """Leave with a one-line answer if the hook is still blocked at the hard limit, for blocking calls no deadline reaches."""

    def __init__(self, seconds: float, event: str, said: str):
        self.line = json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": said}})
        self.lock = threading.Lock()
        self.timer = threading.Timer(seconds, self.fire)
        self.timer.daemon = True

    def fire(self) -> None:
        if self.lock.acquire(blocking=False):
            print(self.line, flush=True)
            leave(0)

    def say(self, line: str) -> None:
        """Print the answer unless the watchdog is already giving its own."""
        if self.lock.acquire(blocking=False):
            print(line, flush=True)
        self.timer.cancel()


def guard(db, hard: float) -> None:
    """Stop any query running past the hard limit, and wait on locks only for the time left."""
    db.set_progress_handler(lambda: 1 if time.monotonic() > hard else 0, 10000)
    db.execute(f"PRAGMA busy_timeout = {max(1, int((hard - time.monotonic()) * 1000))}")


def hook(stdin: str) -> None:
    """Print the session's context. A session must always start, so any failure becomes one line."""
    began = time.monotonic()
    deadline, hard = began + HOOK_SECONDS, began + HOOK_HARD_SECONDS
    dog = Watchdog(HOOK_HARD_SECONDS, "SessionStart", "Tabstop ran out of time loading this project's notes. Ask with: tabstop status")
    dog.timer.start()
    try:
        data = json.loads(stdin)
        db = database.connect(wait=HOOK_SECONDS, deadline=deadline)
        try:
            cwd, session = data.get("cwd") or os.getcwd(), data.get("session_id", "")
            notice = read_own(db, data, deadline)
            started = reader.start(SELF)
            guard(db, hard)
            # One read snapshot: the delivery boundary and the card come from the same moment, and only the boundary is acknowledged.
            db.execute("BEGIN")
            try:
                generation = database.meta_value(db, "rebuild_generation")
                busy = database.meta_value(db, "rebuilding") == 1  # the raw mark, read in the snapshot: a rebuild ending later cannot make this card acknowledgeable
                top = database.max_seq(db)
                cursor = database.delivered_to(db, session) or 0 if session else 0
                names = tuple({name for name in (session, Path(data["transcript_path"]).stem if data.get("transcript_path") else "") if name})
                found = render.source_problem_lines(db, names, cursor, top)
                notice = "\n".join(part for part in (notice, backlog_line(db, started or reader.running(), min(deadline, time.monotonic() + 0.5))) if part)
                notice = "\n".join(part for part in (notice, *found) if part)
                context = ("Tabstop is rebuilding its notes, so none are shown yet. They return on your next prompt."
                           if busy else session_context(db, cwd, session, notice))
            finally:
                if db.in_transaction:
                    db.execute("COMMIT")
            if session and not busy and not reader.rebuilding(db) and database.meta_value(db, "rebuild_generation") == generation:
                try:
                    database.mark_delivered(db, session, top)
                except sqlite3.Error:
                    pass
        finally:
            db.close()
    except Exception as error:
        context = f"Tabstop could not load this project's notes: {render.printable(str(error))[:120]}"
    if not context:
        dog.timer.cancel()
        return
    dog.say(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}))


def first_timestamp(db, transcript: str) -> str:
    """Return when a session's transcript began, which is when its card was made. A transcript the scope does not admit is never
    opened: the answer is then empty, as for a missing file."""
    try:
        if not transcript or not database.readable(db, Path(transcript)):
            return ""
        with open(transcript, encoding="utf-8", errors="replace") as file:
            for line in file:
                at = json.loads(line).get("timestamp")
                if at:
                    return at
    except (OSError, ValueError, AttributeError):
        pass
    return ""


def prompt_context(db, data: dict, deadline: float | None = None, hard: float | None = None) -> str:
    """Catch up and say what is new since this session's previous turn, and whether anything is still unread."""
    deadline = deadline if deadline is not None else time.monotonic() + PROMPT_SECONDS
    notice = read_own(db, data, deadline)
    started = reader.start(SELF)
    if hard is not None:
        guard(db, hard)
    cwd = os.path.realpath(data.get("cwd") or os.getcwd())
    if projects.is_ignored(cwd, database.ignored_paths(db)):
        return ""
    session = data.get("session_id", "")
    root = projects.attribute(cwd, database.session_root(db, session))
    if not projects.event_in_scope(cwd, database.scope_folders(db)):
        return ""
    project = projects.project_id(root)
    context = render.changes_since_last_turn(db, project, session, first_timestamp(db, data.get("transcript_path", "")),
                                            datetime.now(timezone.utc), (Path(data["transcript_path"]).stem,) if data.get("transcript_path") else ())
    background = backlog_line(db, started or reader.running(), min(deadline, time.monotonic() + 0.5))
    return render.printable_lines("\n".join(part for part in (context, notice, background) if part))


def prompt(stdin: str) -> None:
    """Add what is new since this session's previous turn, and nothing at all when nothing is."""
    began = time.monotonic()
    deadline, hard = began + PROMPT_SECONDS, began + PROMPT_HARD_SECONDS
    dog = Watchdog(PROMPT_HARD_SECONDS, "UserPromptSubmit", "Tabstop could not check for changes in time.")
    dog.timer.start()
    try:
        data = json.loads(stdin)
        db = database.connect(wait=PROMPT_SECONDS, deadline=deadline)
        try:
            context = prompt_context(db, data, deadline, hard)
        finally:
            db.close()
    except Exception as error:
        context = f"Tabstop could not check for changes: {render.printable(str(error))[:120]}"
    if context:
        dog.say(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}))
    else:
        dog.timer.cancel()


def stop(stdin: str) -> None:
    """Save this session's new bytes when a reply ends, so a note written now is stored before Claude exits. It prints nothing,
    starts no reader and delivers or acknowledges nothing: the prompt and session hooks deliver. Any failure is silent, and a hard
    watchdog ends the process quietly before the install timeout, whatever it is blocked on."""
    began = time.monotonic()
    hard = began + STOP_HARD_SECONDS
    dog = threading.Timer(STOP_HARD_SECONDS, lambda: leave(0))
    dog.daemon = True
    dog.start()
    try:
        deadline = began + PROMPT_SECONDS
        data = json.loads(stdin)
        db = database.connect(wait=PROMPT_SECONDS, deadline=deadline)
        try:
            guard(db, hard)
            read_own(db, data, deadline)
        finally:
            db.close()
    except Exception:
        pass
    dog.cancel()

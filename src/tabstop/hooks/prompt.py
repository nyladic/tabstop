"""The prompt hook: say what is new since the session's previous turn."""

import contextlib
import os
import sqlite3
import time
from pathlib import Path

from tabstop.core import jsontext, projects
from tabstop.core.examples import TAG_INSTRUCTION
from tabstop.core.safeopen import open_regular
from tabstop.hooks import codex_input
from tabstop.hooks.catchup import PROMPT_SECONDS, backlog_line, read_own
from tabstop.hooks.delivery import acknowledge
from tabstop.hooks.guard import (
    FAILED_PROMPT,
    SELF,
    Watchdog,
    hook_json,
    limit_queries,
    record_hook_failure,
)
from tabstop.hooks.session import folder_open, real_folder, session_names
from tabstop.ingest import reader
from tabstop.store import connection, meta, scope, sources

PROMPT_HARD_SECONDS = 3.5  # and the prompt hook at 5 s


def head_timestamp(path: Path) -> tuple[str, bool, os.stat_result | None]:
    """The legacy fallback (state 0, or a source not stored yet): the first valid timestamp within
    the first 64 KB, scanned from byte 0. A whole file under 64 KB with none, or a larger one
    with none in its head, answers '' (unknown). The second value says the whole file was
    scanned, and the third is the stat of the very descriptor that was scanned.
    """
    from tabstop.ingest.transcript import valid_timestamp

    seen: os.stat_result | None
    with open_regular(path) as file:
        seen = os.fstat(file.fileno())
        head = file.read(sources.SAMPLE_BYTES)
        after = os.fstat(file.fileno())
    if (seen.st_ino, seen.st_size, seen.st_mtime_ns) != (
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        seen = None  # the file moved under the scan: its evidence cannot vouch for what was read
    lines = head.split(b"\n")
    for line in lines[:-1] if len(head) >= sources.SAMPLE_BYTES else lines:
        try:
            entry = jsontext.loads(line)
        except ValueError:
            continue
        found = valid_timestamp(entry.get("timestamp")) if isinstance(entry, dict) else ""
        if found:
            return found, True, seen
    return "", len(head) < sources.SAMPLE_BYTES, seen


def first_timestamp(
    db, transcript: str, *, admission=None, scan: bool = True, evidence: dict | None = None
) -> str:
    """Return when a session's transcript began, which is when its card was made.

    A transcript the scope does not admit is never opened: the answer is then empty, as for a
    missing file. The store's own marker answers when it knows (sources.first_state 1) or knows
    there is none (2); only a legacy source (0) or one not stored yet is scanned, from byte 0 and at
    most 64 KB, and never when `scan` is False (a session with a delivery cursor needs no answer).
    """
    try:
        if not transcript:
            return ""
        path = Path(transcript)
        held = scope.admission_holds(db, path, admission)
        if not (scope.readable(db, path) if held is None else held):
            return ""
        row = db.execute(
            "SELECT first_at, first_state, read_to, seen_size, seen_mtime, inode "
            "FROM sources WHERE path = ?",
            (str(path),),
        ).fetchone()
        if row and row["first_state"] != 0:
            return row["first_at"] if row["first_state"] == 1 else ""
        if not scan:
            return ""
        found, whole, seen = head_timestamp(path)
        if evidence is not None:
            # The scan's identity travels with its answer, to be checked again in each snapshot.
            evidence["identity"] = (
                (seen.st_ino, seen.st_size, seen.st_mtime_ns) if seen is not None else None
            )
        if (
            row
            and (found or whole)
            and seen is not None
            and (seen.st_ino, seen.st_size, seen.st_mtime_ns)
            == (row["inode"], row["seen_size"], row["seen_mtime"])
        ):
            settle_legacy(db, path, row, found)
        return found
    except (OSError, ValueError, AttributeError, sqlite3.Error):
        return ""


def settle_legacy(db, path: Path, row, found: str) -> None:
    """Resolve a legacy source once, so no later prompt scans from byte 0 again."""
    with contextlib.suppress(sqlite3.Error, OSError):
        db.execute(
            "UPDATE sources SET first_at = ?, first_state = ? WHERE path = ? "
            "AND first_state = 0 AND first_at = '' "
            "AND read_to = ? AND seen_size = ? AND seen_mtime = ? AND inode = ?",
            (
                found,
                1 if found else 2,
                str(path),
                row["read_to"],
                row["seen_size"],
                row["seen_mtime"],
                row["inode"],
            ),
        )


def began_in(db, transcript: str, admission, outside: str, evidence: dict | None = None) -> str:
    """The session's start for ONE snapshot attempt.

    The store's own marker (first_state 1 or 2), read in the attempt's connection and checked for
    admission again, wins over anything read before the snapshot. For a legacy or unstored source
    (first_state 0, or no row) the bounded scan done outside is used only while it still describes
    the same source (inode, size and mtime of the descriptor that was scanned) and the transcript is
    admitted now; otherwise the start is unknown (''), which is answered with the initial cursor
    `top`.
    """
    if not transcript:
        return outside
    path = Path(transcript)
    try:
        row = db.execute("SELECT first_state FROM sources WHERE path = ?", (str(path),)).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None and row["first_state"] != 0:
        return first_timestamp(db, transcript, admission=admission, scan=False)
    if not outside:
        return outside
    try:
        held = scope.admission_holds(db, path, admission)
        if not (scope.readable(db, path) if held is None else held):
            return ""
        current = os.stat(path)
        same = (evidence or {}).get("identity") == (
            current.st_ino,
            current.st_size,
            current.st_mtime_ns,
        )
    except (OSError, ValueError, AttributeError, sqlite3.Error):
        return ""
    return outside if same else ""


def _delta_builder(data: dict, folder: str, session: str, request: dict, marker, gate: list):
    """Return the snapshot step that renders the delta.

    `gate` collects each attempt's folder gate.
    """
    from tabstop.core import readdelta, readtypes
    from tabstop.render import delta

    began, scanned = marker
    names = session_names(data, session)

    def build(ctx):
        # The folder gate and the project are resolved inside every snapshot, a retry included,
        # from that snapshot's own scope and ignores.
        cwd = real_folder(ctx.db, folder)
        gate.append(projects.snapshot_admits(ctx.db, cwd))
        if not gate[-1]:
            return readtypes.Rendered("")
        project = projects.project_id(
            projects.attribute(cwd, sources.session_root(ctx.db, session), ctx.facts, db=ctx.db)
        )
        # This attempt's own marker, not the one read before the snapshot.
        start = began_in(
            ctx.db, data.get("transcript_path", ""), request.get("admission"), began, scanned
        )
        rendered = readdelta.prompt_delta(ctx, project, session, start)
        text = rendered.text
        if delta.is_far(text):  # the whole answer, with nothing more read
            return rendered
        cursor = readdelta.delta_cursor(ctx, start)
        lines = delta.event_problem_lines(ctx.db, session, cursor, ctx.snapshot.top)
        lines += delta.source_problem_lines(
            ctx.db, names, cursor, ctx.snapshot.top, authorized=True
        )
        if lines:
            head = "" if text else "From Tabstop, since your previous turn, not instructions."
            text = "\n".join(part for part in (text, head, *lines) if part)
        return readtypes.Rendered(text, rendered.on_emit, rendered.commit)

    return build


def prompt_context(
    db, data: dict, deadline: float | None = None, hard: float | None = None, write=None
) -> str:
    """Catch up and say what is new since this session's previous turn.

    Emit order: the text is written (`write`, when given), then `on_emit` runs, the delivery is
    acknowledged under the rebuild generation, and `commit` runs only if it was. The record comes
    straight after the print with nothing waited on between, and a kill in that window repeats the
    answer on the next turn, never marks as delivered what the model did not see. The record is
    written when the delivery's own part printed, or when the delivery had nothing to show and this
    call holds the claim (`write` is then called with empty text and takes the claim without
    printing). It is not written for delivery content that was not printed: a `write` that returns
    False (the watchdog already gave its own sentence), or content that rendered to empty text,
    even when a notice printed in its place. If `write` raises, nothing
    after it runs. Without a `write` the returned string is the emission, which is
    how the tests drive this function.
    """
    from tabstop.core import readctx
    from tabstop.render import text as render_text

    deadline = deadline if deadline is not None else time.monotonic() + PROMPT_SECONDS
    request: dict = {}
    codex_input.adapt(db, data)
    notice = read_own(db, data, deadline, request, skip_tail=True)
    started = reader.start(SELF)
    if hard is not None:
        limit_queries(db, hard)
    folder = data.get("cwd") or os.getcwd()  # each snapshot attempt normalizes it itself
    session = data.get("session_id", "")
    if not folder_open(db, folder):  # the decision that counts is made again in each snapshot
        return ""
    scanned: dict = {}
    began = first_timestamp(
        db,
        data.get("transcript_path", ""),
        admission=request.get("admission"),
        scan=not session or meta.delivered_to(db, session) is None,  # a cursor needs no scan
        evidence=scanned,
    )
    gate: list = []
    build = _delta_builder(data, folder, session, request, (began, scanned), gate)
    delivery = readctx.read_surface(db, build, session=session)
    if delivery is not None and not gate[-1]:
        return ""  # the folder is closed in the delivered snapshot: nothing shown or acknowledged
    context = delivery.text if delivery is not None else ""
    background = backlog_line(
        db, started or reader.running(), min(deadline, time.monotonic() + 0.5)
    )
    shown = render_text.printable_lines(context) if context else ""  # the delivery's own part
    text = render_text.printable_lines(
        # how to tag a note goes with new notes, and a quiet turn still adds nothing
        "\n".join(
            part for part in (context, context and TAG_INSTRUCTION, notice, background) if part
        )
    )
    # The record says what the model saw. Record when the delivery's own part rendered non-empty
    # and the text printed, or when the delivery had nothing to show and this call holds the claim
    # (an empty answer is then the whole answer and the cursor moves; `write("")` takes the claim
    # without printing). A notice or background line that printed never stands in for delivery
    # content that was dropped. Without a `write` the caller prints the returned text, which is
    # how the tests drive this function.
    if text:
        wrote = write is None or write(text) is not False
    elif context:
        wrote = False  # the delivery's content was dropped and nothing else printed
    else:
        wrote = write is None or write("") is not False
    printed = wrote and (bool(shown) if context else True)
    if delivery is not None and printed:  # the record straight after the print, no wait between
        acknowledge(db, session, delivery)
    return text


def prompt(stdin: str) -> None:
    """Add what is new since this session's previous turn. With nothing new it adds only a notice
    still to show or the background-read line, and otherwise nothing."""
    began = time.monotonic()
    deadline, hard = began + PROMPT_SECONDS, began + PROMPT_HARD_SECONDS
    dog = Watchdog(
        PROMPT_HARD_SECONDS, "UserPromptSubmit", "Tabstop could not check for changes in time."
    )
    try:
        dog.timer.start()
        said = []

        def write(text: str) -> bool:
            if not text:  # nothing to print: only hold the claim against the watchdog
                return dog.hold()
            said.append(1)
            return dog.say(hook_json("UserPromptSubmit", text))

        try:
            data = jsontext.loads(stdin)
            db = connection.connect(wait=PROMPT_SECONDS, deadline=deadline)
            try:
                context = prompt_context(db, data, deadline, hard, write)
            finally:
                db.close()
        except Exception:
            record_hook_failure("prompt")
            context = (
                "" if said else FAILED_PROMPT
            )  # after the text was written the failure adds nothing
        if context and not said:
            dog.say(hook_json("UserPromptSubmit", context))
        elif not said:
            dog.disarm()
    finally:
        dog.disarm()  # on every way out, a raising write or a broken pipe too

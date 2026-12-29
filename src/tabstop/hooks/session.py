"""The session-start hook: the card, the note instruction and what the reader still owes."""

import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path

from tabstop.core import jsontext, projects
from tabstop.core.examples import TAG_INSTRUCTION, example
from tabstop.hooks import codex_input
from tabstop.hooks.catchup import backlog_line, read_own
from tabstop.hooks.delivery import acknowledge
from tabstop.hooks.guard import (
    FAILED_SESSION,
    NEWER_STORE_SESSION,
    SELF,
    Watchdog,
    hook_json,
    limit_queries,
    proof_line,
    record_hook_failure,
)
from tabstop.ingest import reader
from tabstop.store import connection, errors, refs, scope, sources

HOOK_SECONDS = 5
HOOK_HARD_SECONDS = 11  # Claude Code kills the session hook at 15 s
MAX_OTHER_PROJECTS = 8
NOTE_INSTRUCTION = (
    "Tabstop keeps this project's notes between sessions. When something new happens, end "
    "the reply with note lines, as the very last lines. One fact per note, in one type.\n"
    "`tabstop now:` where the work stands now, only when it changed. Never a choice or its "
    "reason.\n"
    "`tabstop decided:` a choice, plan or date the user made or agreed to, even casually, "
    "because why.\n"
    "`tabstop rule:` what must always or never be done from now on.\n"
    "If a note Tabstop has shown you already says it, write nothing. When a note changes "
    "one, add its id, as in `tabstop decided: what, because why, was: <id>`. Use only an ID"
    " Tabstop has shown you, copied whole (a letter and 14 hex).\n"
    "After the type, write one short plain sentence of about 12 words at most, with no "
    "colons or semicolons. Two facts are two notes. Keep the name, number or file that "
    "matters.\n"
    'Name the thing directly. Never start a note with "You". Name the agent, Claude or '
    "Codex, for what it does, e.g.\n"
    f"`{example('now')}`\n"
    f"`{example('decided')}`\n"
    f"`{example('rule')}`\n"
    f"{TAG_INSTRUCTION}\n"
    "Record only what the user said or what you did. Say the user chose something only if "
    "their own words did. Never write a next step or your own plan. Nothing new, no line. "
    "Never write a secret, password, token or key.\n"
    "To look something up, run `tabstop search <words>`."
)


def real_command() -> str:
    """Name this exact program, because a tool's shell may not have tabstop on its path."""
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(SELF))}"


def for_claude(text: str) -> str:
    """Name the command Claude will run: `tabstop` where it is on the path, else this program."""
    if shutil.which("tabstop"):
        return text
    return re.sub(
        r"\btabstop (status|search)\b",
        lambda found: f"{real_command()} {found.group(1)}",
        text,
    )


def other_projects(db, project: str, ctx=None) -> str:
    """Name the other projects, most recent first, from the authorized names and recency of one
    snapshot (no statuses are computed). With no `ctx` it opens a snapshot of its own; the
    session start passes the one its card was read under.
    """
    from tabstop.core import readctx
    from tabstop.core.projects import is_throwaway

    own = ctx is None
    ctx = readctx.ReadContext(db) if own else ctx
    try:
        meta = ctx.meta
        last = dict(meta.last_seen)
        for key in meta.roots.keys() - last.keys():  # one known only by notes filed under it
            if at := refs.newest_filed(ctx.db, key):
                last[key] = at
        rows = [
            meta.names[key]
            for key in sorted(last, key=lambda key: last[key], reverse=True)
            if key and key != project and key in meta.roots and not is_throwaway(meta.roots[key])
        ]
    finally:
        if own:
            ctx.close()
    if not rows:
        return ""
    names = ", ".join(rows[:MAX_OTHER_PROJECTS])
    if len(rows) > MAX_OTHER_PROJECTS:
        names += f" and {len(rows) - MAX_OTHER_PROJECTS} more"
    return f"Other projects are {names}. See one with tabstop status <name>."


def real_folder(db, folder: str) -> str:
    """The real path of a folder: from the open snapshot's facts when one is open on THIS
    connection, else a fresh look.
    """
    facts = projects.snapshot_facts(db)
    return facts.realpath(folder) if facts is not None else os.path.realpath(folder)


def folder_open(db, folder: str) -> bool:
    """Whether the hook's folder passes the gate at all: not ignored, and inside the scope."""
    cwd = real_folder(db, folder)  # inside a snapshot: its facts and its membership
    if projects.open_snapshot(db) is not None:
        return projects.snapshot_admits(db, cwd)
    return not projects.is_ignored(cwd, scope.ignored_paths(db)) and projects.event_in_scope(
        cwd, scope.scope_folders(db), db=db
    )


def session_context(
    db, folder: str, session: str, notice: str = "", ctx=None, evidence=None
) -> str:
    """Join the card, the note instruction and anything the reader still owes.

    An ignored folder gets nothing. The session start passes `ctx`, its one snapshot, and the card
    and the other projects are read from it.
    """
    from tabstop.render import card
    from tabstop.render import text as render_text
    from tabstop.render.evidence import CARD_CHARS, NOTICE_CHARS, capped, printable_body

    cwd = real_folder(db, folder)
    if projects.open_snapshot(db) is not None:
        if not projects.snapshot_admits(db, cwd):
            return ""
    elif projects.is_ignored(cwd, scope.ignored_paths(db)) or not projects.event_in_scope(
        cwd, scope.scope_folders(db), db=db
    ):
        return ""
    root = projects.attribute(
        cwd, sources.session_root(db, session), projects.snapshot_facts(db), db=db
    )
    project = projects.project_id(root)
    if notice:  # Tabstop's own words, so its command is named as this machine runs it
        notice = capped(render_text.printable_lines(for_claude(notice)).split("\n"), NOTICE_CHARS)
    if not root:
        parts = ["This folder is not a Tabstop project, so there are no notes for it."]
    elif refs.has_project(db, project):
        # the notices go out with the card, so they come out of its limit
        room = CARD_CHARS - (len(notice) + 1 if notice else 0)
        text = card.card(db, project, limit=room, ctx=ctx, evidence=evidence, own=for_claude)
        parts = (evidence.card_lines if evidence else []) or [text]
    else:
        parts = [
            f"Tabstop has no notes yet for {projects.base_name(root)}, a project new to it. "
            "Each note gets an ID, which is not a commit."
        ]
        say = evidence.proof_line if evidence else proof_line
        if line := say(db, project):
            parts.append(line)
        if evidence:
            parts += evidence.lines(db, project)
    if notice:
        parts.append(notice)
    body = printable_body(parts)
    others = other_projects(db, project, ctx=ctx)
    tail = [for_claude(part) for part in (others, NOTE_INSTRUCTION) if part]
    after = render_text.printable_lines("\n".join(tail))
    if evidence:  # kept, so the last look before the print can drop lines and cap again
        evidence.body, evidence.tail = body, after
    return "\n".join([capped(body), after])


def session_names(data: dict, session: str) -> tuple:
    """Name the session and its transcript, whose problem lines the card may show."""
    transcript = Path(data["transcript_path"]).stem if data.get("transcript_path") else ""
    return tuple({name for name in (session, transcript) if name})


def hook(stdin: str) -> None:
    """Print the session's context. A session must always start, so any failure becomes one line."""
    began = time.monotonic()
    deadline, hard = began + HOOK_SECONDS, began + HOOK_HARD_SECONDS
    said: list = []
    dog = Watchdog(
        HOOK_HARD_SECONDS,
        "SessionStart",
        "Tabstop ran out of time loading this project's notes. To see them, run tabstop status.",
    )
    try:
        dog.timer.start()
        try:
            data = jsontext.loads(stdin)
            db = connection.connect(wait=HOOK_SECONDS, deadline=deadline)
            try:
                context = start_session(db, data, dog, said, deadline, hard)
            finally:
                db.close()
        except errors.SchemaMismatch:  # `tabstop status` opens the same store, so it fails too
            context = "" if said else NEWER_STORE_SESSION
        except Exception:
            record_hook_failure("hook")
            context = (
                "" if said else FAILED_SESSION
            )  # after the text was written a failure adds nothing
        if not context or said:
            if not said:
                dog.disarm()
            return
        dog.say(hook_json("SessionStart", context))
    finally:
        dog.disarm()  # on every way out, a raising write or a broken pipe too


def start_session(db, data: dict, dog, said: list, deadline: float, hard: float) -> str:
    """Read this session's transcript, say the card once, and acknowledge what was said."""
    from tabstop.core import readctx, readtypes
    from tabstop.render import delta
    from tabstop.render.evidence import Evidence

    codex_input.adapt(db, data)
    cwd, session = data.get("cwd") or os.getcwd(), data.get("session_id", "")
    notice = read_own(db, data, deadline)
    started = reader.start(SELF)
    limit_queries(db, hard)
    why: list = []
    gate = {}
    names = session_names(data, session)
    evidence = Evidence(cwd)  # one git budget, shared by a second render

    def build(ctx):
        # One read snapshot: the card, the other projects and the problem lines come from it,
        # and only its `top` is acknowledged.
        cursor = ctx.cursor or 0
        evidence.start(ctx.snapshot)
        gate["open"] = folder_open(db, cwd)  # the folder gate first, then the authorized query
        found = (
            delta.source_problem_lines(db, names, cursor, ctx.snapshot.top, authorized=True)
            if gate["open"]
            else []
        )
        backlog = backlog_line(
            db, started or reader.running(), min(deadline, time.monotonic() + 0.5)
        )
        lines = "\n".join(part for part in (notice, backlog) if part)
        lines = "\n".join(part for part in (lines, *found) if part)
        context = session_context(db, cwd, session, lines, ctx=ctx, evidence=evidence)
        return readtypes.Rendered(context)

    delivery = readctx.read_surface(db, build, session=session, refused=why.append)
    if delivery is None:
        # A rebuild under way says so (a fixed sentence); a double revocation prints nothing.
        if why == ["rebuilding"]:
            return (
                "Tabstop is rebuilding its notes, so none are shown yet. "
                "They return on your next prompt."
            )
        return ""
    context = evidence.current(db, delivery.text)  # the last look before the print
    if delivery.text and not context:
        return ""
    # A card with nothing to show is the whole answer: it is recorded while this call holds the
    # claim (`hold` takes it without printing), so a watchdog sentence is never followed by it.
    if context:
        printed = dog.say(hook_json("SessionStart", context))
        said.append(1)
    else:
        printed = dog.hold()
    # A closed folder acknowledges nothing, as on the prompt path. The record follows the print at
    # once, and only if this call printed a card that had content (the watchdog may hold the claim)
    # or the card had nothing to show; a kill between them repeats the answer on the next turn.
    if printed:
        acknowledge(db, session if gate.get("open") else "", delivery)
    return context

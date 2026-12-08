"""The overview and one project's status."""

import os
from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.commands.folders import settle
from tabstop.cli.output import (
    ambiguous,
    fail,
    is_on,
    prose_width,
    show_json,
    styler,
    unknown_project,
)
from tabstop.cli.snapshot import here_project, in_snapshot
from tabstop.core import projects, safewalk
from tabstop.core import view as views
from tabstop.hooks.catchup import transcripts_root
from tabstop.render import notes as render_notes
from tabstop.render import overview, text
from tabstop.render import status as render_status
from tabstop.render import todo as todo_view
from tabstop.store import connection, refs


def history_count() -> int:
    """Count the project folders in Claude Code's history that hold a session."""
    root, found = transcripts_root(), 0
    try:
        for folder in os.scandir(root):
            try:
                found += folder.is_dir(follow_symlinks=False) and any(
                    entry.name.endswith(".jsonl") for entry in os.scandir(folder.path)
                )
            except OSError:
                continue
    except OSError:
        return 0
    return found


def off_data(db=None) -> dict:
    return {
        "version": 1,
        "off": True,
        "notes_kept": holds_notes(db) if db is not None else False,
        "found_folders": history_count(),
        "history": text.printable(text.tilde(str(transcripts_root()))),
        "turn_on_one_folder": "tabstop install --here",
    }


KEPT = "Tabstop is off here. Your earlier notes are kept"
TURN_ON_AGAIN = "To turn it on again, run tabstop install <folder>."


def holds_notes(db) -> bool:
    """True when the store holds anything an earlier read kept."""
    return any(
        db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
        for table in ("sources", "event_rows")
    )


def off_message(db=None) -> str:
    """Say what every reading command says before Tabstop is turned on."""
    if db is None:
        db = connection.connect()
        try:
            return off_message(db)
        finally:
            db.close()
    if holds_notes(db):
        return f"{KEPT}. {TURN_ON_AGAIN}"
    data = off_data()
    head = "Tabstop is off, so it has read nothing."
    if not data["found_folders"]:
        return (
            f"{head}\nNo Claude Code history found in {data['history']}. To turn it on for a "
            "project, run tabstop install <folder>. To read Codex sessions too, run "
            "tabstop install --codex."
        )
    return "\n".join(
        [
            head,
            "It found Claude Code history from "
            f"{text.counted(data['found_folders'], 'folder')} in {data['history']}.",
            "To turn it on for a project, run tabstop install ~/path/to/project.",
            "To turn it on for this folder, run tabstop install --here.",
        ]
    )


def status_json(db, seen, project: str, now: datetime) -> dict:
    data = render_status.status_data(db, seen, project, now)
    return {
        "version": 1,
        "project": data["project"],
        "folder": data["folder"],
        "store": data["store"],
        "problems": data["problems"],
        "activity": data["activity"] or None,
        "messages": data["messages"],
        "commits": data["commits"],
        "last_commit": data["last_commit"],
        "tests": data["tests"],
        "proof": data["proof"],
        **{
            key: [render_notes.note_data(n, data["project"]) for n in group]
            for _, key, group in data["sections"]
        },
        **todo_view.status_json(db, project, now),
    }


def empty_status_json(db, seen, entry: dict, now: datetime) -> dict:
    """The status object of a folder that is on and has recorded nothing yet."""
    data = status_json(db, seen, projects.project_id(entry["folder"]), now)
    return {**data, "project": entry["project"], "folder": entry["folder"]}


def status(
    db,
    name: str,
    now: datetime,
    as_json: bool = False,
    everything: bool = False,
    sections: tuple = (),
    with_unclear: bool = False,
) -> None:
    """Print everything known about a project, read in one snapshot and printed only once it is
    accepted.
    """
    from tabstop.core import readctx

    options = (everything, sections, with_unclear)
    outcome: dict = {}

    def build(ctx):
        return read_status(db, ctx, name, now, as_json, options, outcome)

    if readctx.read_surface(db, build) is None:
        fail("something changed while this ran", "Nothing was shown. Run it again.")
    from tabstop.cli.settings import stale_hook_warning
    from tabstop.cli.target import stray_line
    from tabstop.core.projects import stray_git

    # every check is on the project that was read: the folder it resolved to, and only with no name
    # given the current folder
    where = outcome.get("folder") or ("" if name else os.getcwd())
    if not as_json and where and (stray := stray_git(where)):
        emit.line(stray_line(where, stray), file=emit.stderr())
    started = where if name else os.getcwd()  # the session's folder, not the project's root
    if not as_json and where and (warning := stale_hook_warning(started)):
        emit.line(warning, file=emit.stderr())  # before the screen, which may end the command
    if not as_json and where:
        for line in coverage_lines(db, where, started):
            emit.line(line, file=emit.stderr())
    print_status(outcome)


def coverage_lines(db, folder: str, started: str) -> list[str]:
    """What status says about hooks: a project that is on with none covering it, and two sources
    in Codex. The project says whether it is on, the session's folder `started` says which settings
    files can cover it. The one coverage function answers, and each tool is asked once."""
    from tabstop.cli import coverage
    from tabstop.store import scope as store_scope

    on = bool(store_scope.scope_entries(db, folder))
    return coverage.lines(started, on, coverage.codex_homes_to_check(db))


def status_screen(db, project: str, now: datetime, options: tuple, ctx=None) -> str:
    """Render the person's screen for one project."""
    everything, sections, with_unclear = options
    return render_status.status_view(
        db,
        project,
        now,
        styler(emit.stdout()),
        prose_width(),
        everything,
        tuple(sections),
        with_unclear,
        ctx=ctx,
    )


def read_status(db, ctx, name, now, as_json: bool, options: tuple, outcome: dict):
    """Read one attempt's status into `outcome`; a retry starts it over."""
    from tabstop.core import readdelta, readtypes

    outcome.clear()
    target = name or here_project(db)  # this attempt's own, so a retry resolves it again
    outcome["target"] = target
    outcome[
        "here"
    ] = not name  # the current folder, named to a person as this folder, never by its ID
    if not target:
        outcome["nowhere"] = True
        return readtypes.Rendered("")
    found = readdelta.resolve_project(ctx.meta, target)
    named = {k: r for k, r in ctx.meta.roots.items() if k not in ctx.meta.collisions}
    project, on, same = settle(
        db, named, target, found if found and refs.has_project(db, found) else ""
    )
    outcome["folder"] = named.get(project) or (on["folder"] if on else "")  # the project's own
    if same:
        outcome["on_matches"] = same
        return readtypes.Rendered("")
    if project and not as_json and refs.has_project(db, project):  # the screen reads one closure
        outcome["text"] = status_screen(db, project, now, options, ctx)
        return readtypes.Rendered(outcome["text"])
    if (
        on
        and not as_json
        and not options[1]
        and (held := todo_view.only_todos(db, set(), True, named))
    ):
        # an installed folder that holds only to-do items still has something to show
        mine = [h for h in held if h[0] == projects.project_id(on["folder"])]
        if mine:
            outcome["text"] = todo_view.only_screen(
                mine[0][1], mine[0][2], now, prose_width(), styler(emit.stdout()), options[0]
            )
            return readtypes.Rendered(outcome["text"])
    # JSON, and the diagnostics for an unknown or ambiguous name, use the full view
    seen = views.view(db, now)
    matches: list = []
    if not project:
        project, matches = views.resolve(db, seen, target)
    if matches:
        outcome["matches"] = matches
    elif not project or not refs.has_project(db, project):
        outcome["none"] = views.did_you_mean(db, seen, target)
        outcome["on"] = on
        if on and as_json:
            outcome["json"] = empty_status_json(db, seen, on, now)
    elif as_json:
        outcome["json"] = status_json(db, seen, project, now)
    else:
        outcome["text"] = status_screen(db, project, now, options)
    return readtypes.Rendered("")


def print_status(outcome: dict) -> None:
    """Print what the accepted snapshot found, or refuse the way it says."""
    if "nowhere" in outcome:
        fail("This folder is not a Tabstop project", "To see your projects, run tabstop.")
    name = outcome["target"]
    if "matches" in outcome:
        ambiguous("status", name, outcome["matches"])
    if outcome.get("on_matches"):
        ambiguous("status", name, outcome["on_matches"])
    if "none" in outcome and outcome.get("on"):
        if "json" in outcome:
            show_json(outcome["json"])
        else:
            emit.line(is_on(outcome["on"]["project"]))
        return
    if "none" in outcome:
        unknown_project("this folder" if outcome.get("here") else name, outcome["none"])
    if "json" in outcome:
        show_json(outcome["json"])
        return
    emit.line(outcome["text"])
    if linked := safewalk.linked_folders(transcripts_root()):
        emit.line(
            f"{text.counted(linked, 'linked folder')} skipped. Tabstop does not follow links."
        )


def first_run_line(db) -> None:
    """Say how many transcripts a first read found, once its snapshot is accepted."""

    def body():
        refs.authorize_events(db)
        count = db.execute(
            "SELECT COUNT(*) FROM sources WHERE current_cwd IN (SELECT cwd FROM allowed_folders)"
        ).fetchone()[0]
        if count:
            emit.line(f"Read {text.counted(count, 'transcript')}.", file=emit.stderr())

    in_snapshot(db, body)


def overview_command(db, as_json: bool, everything: bool) -> None:
    """The overview, both routes, read and rendered inside one snapshot."""

    def body():
        now = datetime.now(timezone.utc)
        if as_json:
            rows, older, unloaded = overview.overview_rows(
                db, views.view(db, now), now, everything=everything
            )
            show_json(
                {"version": 1, "projects": rows, "older_not_shown": older, "no_notes_yet": unloaded}
            )
        else:
            emit.line(
                overview.overview(
                    db,
                    now,
                    style=styler(emit.stdout()),
                    width=prose_width(),
                    everything=everything,
                )
            )

    in_snapshot(db, body)

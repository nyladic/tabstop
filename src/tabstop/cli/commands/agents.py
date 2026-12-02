"""`tabstop agents`: what each agent run did, and the recorded evidence behind it."""

from datetime import date, datetime, time, timedelta, timezone

from tabstop.cli import emit
from tabstop.cli.commands.folders import settle
from tabstop.cli.output import (
    fail,
    prose_width,
    say,
    say_laid_out,
    show_json,
    styler,
    terminal_width,
)
from tabstop.cli.snapshot import here_project, in_snapshot
from tabstop.core import agents as core
from tabstop.core import projects, snapshots
from tabstop.core import view as views
from tabstop.render import agents as render
from tabstop.render import text
from tabstop.store import refs

USAGE = 2


def label(text: str) -> str:
    """A typed word or a folder name in an error, cleaned as a label."""
    from tabstop.core import textclean

    return textclean.clean(text, "LABEL")


def keep(text: str) -> str:
    """Name the command as `tabstop`, never the program path (design rule 19)."""
    return text


MIN_SUFFIX = 4


def parse_since(word: str | None, now: datetime) -> tuple[datetime, str | None]:
    """The moment a listing starts and the date it was asked for, None for today."""
    today = now.astimezone().date()
    days = {None: 0, "today": 0, "yesterday": 1, "last-week": 7}
    if word in days:
        found, named = today - timedelta(days=days[word]), word if word != "today" else None
    else:
        assert word is not None  # `None` is a key of `days`, so it took the branch above
        try:
            found, named = date.fromisoformat(word), word
        except ValueError:
            fail(
                f"Tabstop cannot read {text.printable(word)} as a date for --since",
                "Use YYYY-MM-DD, yesterday or last-week.",
                code=USAGE,
            )
    return datetime.combine(found, time.min).astimezone(), named


def agents(db, options, as_json: bool) -> None:
    """Print the list or one run's detail once the snapshot is accepted."""
    now = datetime.now(timezone.utc)
    since, named = parse_since(options.since, now)
    in_snapshot(db, lambda: show(db, options, as_json, now, since, named), code=USAGE)


def show(db, options, as_json: bool, now: datetime, since: datetime, named: str | None) -> None:
    seen = views.view(db, now)
    project, found = resolve(db, seen, options)
    if isinstance(project, dict):
        name = text.printable(project["project"])
        if as_json:
            listing = core.collect(
                db, seen.names, projects.project_id(project["folder"]), since, now
            )
            return finish(db, listing, options, True, now, named)
        return say(f"{name} is on. No agent runs are recorded for {name} yet.")
    if found is not None:
        listing = core.collect(db, seen.names, None, since, now, only=found["agent_id"])
        return finish(db, listing, options, as_json, now, named, detail=True)
    listing = core.collect(db, seen.names, project, since, now)
    if not core.stored_runs(db):
        if not as_json:
            return say(render.NOTHING)
        return finish(db, listing, options, True, now, named)
    return finish(db, listing, options, as_json, now, named, project=project)


def resolve(db, seen, options):
    """The project or the one run the person named. A project always wins over an id."""
    word = options.id or options.word
    if not word:
        here = here_project(db) if not options.everywhere else ""
        return (here if here and refs.has_project(db, here) else None), None
    if not options.id:  # a project or an installed folder wins; --id names a run, never a project
        project, matches = views.resolve(db, seen, word)
        project, on, same = settle(db, views.visible_roots(db, seen), word, project)
        if same:
            fail(
                f"{len(same)} folders are named {label(word)} ({label(', '.join(same))})",
                code=USAGE,
            )
        if matches and not project:
            fail(
                f"{len(matches)} folders are named {label(word)} ({label(', '.join(matches))})",
                code=USAGE,
            )
        if project:
            return project, None
        if on:
            return on, None  # a folder that is on with no runs: its entry, not a project id
    found = core.matching(db, word) if len(word) >= MIN_SUFFIX else []
    if len(found) == 1:
        return None, found[0]
    ids = core.short_ids(sorted({r["agent_id"] for r in core.stored_runs(db)}))
    if found:
        shown = ", ".join(sorted(ids[r["agent_id"]] for r in found))
        fail(
            f"The id {label(word)} matches {len(found)} agents ({label(shown)})",
            "Use a longer id.",
            code=USAGE,
        )
    close = views.did_you_mean(db, seen, word)
    way = "To see your projects, run tabstop."
    unknown = f"No project or agent matches {text.printable(word)}"
    fail(unknown, f"{close} {way}".strip(), code=USAGE)


def finish(db, listing, options, as_json: bool, now: datetime, named, detail=False, project=None):
    if as_json or detail:  # the list view's text never opens the trace file
        snapshots.attach(db, listing.runs, listing.rows)
    if as_json:
        return show_json(payload(listing))
    style, width = styler(emit.stdout()), terminal_width()
    if detail:
        entry = listing.runs[0]
        row = listing.rows[entry["run_id"]]
        last = next((r["at"] for r in _edits(db, row) if r["result_state"] == "ok"), None)
        after = core.project_tests_after(db, row, last)
        return say_laid_out(  # laid out to the terminal already, a restore line kept whole
            render.detail_view(
                entry, listing, after, now.astimezone().date(), style, keep, width, options.all_rows
            )
        )
    if not listing.runs:
        return say(empty(db, listing, project, named))
    shown = {
        "since_name": text.short_day(named, now.astimezone().date()) if named else "",
        "today": named is None,
        "since": options.since,
        "everywhere": options.everywhere,
    }
    # the list is laid out at the screen's width like every other list, 96 columns when piped
    say_laid_out(render.list_view(listing, shown, style, keep, prose_width(), options.all_rows))


def _edits(db, row):
    return db.execute(
        "SELECT at, result_state FROM agent_edits WHERE run_id = ? ORDER BY at DESC",
        (row["run_id"],),
    ).fetchall()


def empty(db, listing, project, named) -> str:
    runs = [r for r in core.stored_runs(db) if project is None or r["project"] == project]
    moments = (core.parse_time(r["last_at"]) for r in runs if r["last_at"])
    last = max((moment for moment in moments if moment), default=None)
    since_name = text.short_day(named, datetime.now().date()) if named else ""
    return render.empty_view(listing.project, since_name, named is None, last, keep)


def payload(listing) -> dict:
    return {
        "version": 1,
        "since": listing.since,
        "until": listing.until,
        "scope": listing.scope,
        "project": listing.project,
        "outside": listing.outside,
        "counts": listing.counts,
        "rereading": listing.rereading,
        "agents": listing.runs,
    }

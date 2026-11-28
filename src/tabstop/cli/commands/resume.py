"""`tabstop resume`: where one agent run stopped, and how to carry its work on. Recorded facts only,
and no model is called."""

from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.output import fail, say, say_laid_out, show_json, styler, terminal_width
from tabstop.cli.snapshot import in_snapshot
from tabstop.core import agents as core
from tabstop.core import snapshots
from tabstop.core import view as views
from tabstop.render import resume as render
from tabstop.render import text

USAGE = 2
MIN_ID = 4


def resume(db, options, as_json: bool) -> None:
    now = datetime.now(timezone.utc)
    in_snapshot(db, lambda: show(db, options.id, as_json, now), code=USAGE)


def matching(db, word: str) -> list:
    """The visible runs this word names: the id `tabstop agents` shows (a suffix), the start of the
    full id, or the whole run id."""
    return [
        r
        for r in core.stored_runs(db)
        if r["run_id"] == word
        or (r["agent_id"] and (r["agent_id"].endswith(word) or r["agent_id"].startswith(word)))
    ]


def pick(db, word: str):
    found = matching(db, word) if len(word) >= MIN_ID else []
    if len(found) == 1:
        return found[0]
    shown = text.printable(word)
    if found:
        ids = core.short_ids(sorted({r["agent_id"] for r in core.stored_runs(db)}))
        names = ", ".join(sorted(ids[r["agent_id"]] for r in found))
        fail(
            f"The id {shown} matches {len(found)} agents ({names})", "Use a longer id.", code=USAGE
        )
    if len(word) < MIN_ID:
        fail(f"The id {shown} is too short", f"Give at least {MIN_ID} characters.", code=USAGE)
    fail(f"No agent matches {shown}", "To see today's agents, run tabstop agents.", code=USAGE)


def show(db, word: str, as_json: bool, now: datetime) -> None:
    row = pick(db, word)
    seen = views.view(db, now)
    listing = core.collect(db, seen.names, None, now, now, only=row["agent_id"])
    entry = next(e for e in listing.runs if e["run_id"] == row["run_id"])
    snapshots.attach(db, [entry], listing.rows)
    found = render.facts(entry, row)
    if as_json:
        return show_json(found)
    style, width = styler(emit.stdout()), terminal_width()
    return say_laid_out(render.screen(found, entry, now.astimezone().date(), style, width))

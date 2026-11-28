"""`tabstop check`: whether a passing test run came after the last recorded Claude Code edit."""

import sys
from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.commands.folders import settle
from tabstop.cli.output import (
    ambiguous,
    fail,
    is_on,
    screen_width,
    show_json,
    styler,
    unknown_project,
)
from tabstop.cli.snapshot import here_project
from tabstop.core import agentproof, proof
from tabstop.core import view as views
from tabstop.render.facts import proof_text
from tabstop.render.grid import Grid, blocks, title, wrapped
from tabstop.render.text import printable
from tabstop.store import refs

USAGE_ERROR = 2


def check(db, name: str, as_json: bool) -> None:
    """Print the proof line or object once the snapshot is accepted, and exit 1 when unproven."""
    from tabstop.core import readctx, readdelta, readtypes

    outcome: dict = {}

    def build(ctx):
        outcome.clear()
        outcome["waiting"] = proof.waiting(ctx.db)  # a waiting run may be any project's
        target = name or here_project(db)
        outcome["target"] = target
        outcome[
            "here"
        ] = not name  # the current folder, named to a person as this folder, never by its ID
        found = readdelta.resolve_project(ctx.meta, target) if target else ""
        named = {k: r for k, r in ctx.meta.roots.items() if k not in ctx.meta.collisions}
        project, on, same = (
            settle(db, named, target, found if found and refs.has_project(db, found) else "")
            if target
            else ("", None, [])
        )
        if same:
            outcome["on_matches"] = same
        elif project and refs.has_project(db, project):
            outcome["found"] = proof.read(ctx.db, project)
            outcome["note"] = agentproof.disclose(ctx.db, project, outcome["found"])
            outcome["name"] = ctx.meta.names.get(project, project)
        elif target:
            seen = views.view(db, datetime.now(timezone.utc))
            outcome["matches"] = views.resolve(db, seen, target)[1]
            outcome["suggest"] = views.did_you_mean(db, seen, target)
            outcome["on"] = on if not outcome["matches"] else None
        return readtypes.Rendered("")

    if readctx.read_surface(db, build) is None:
        fail(
            "Something changed while this ran", "Nothing was shown. Run it again.", code=USAGE_ERROR
        )
    report(outcome, as_json)


def print_check(name: str, found, note: str) -> None:
    """The check's screen: a header and the one row, or one sentence when nothing, or only docs,
    was edited."""
    width, style = screen_width(), styler(emit.stdout())
    row = proof_text(found, note)
    if row is None:
        lead = f"Only docs edited in {name}" if found.only_docs else f"No edits recorded for {name}"
        text_ = f"{lead}, so no test run is needed. "
        emit.line("\n".join(wrapped(text_ + f"To see it, run tabstop status {name}.", width)))
        return
    state = "needs you" if row[0] == "!" else "ok"
    top = title("check", [printable(name), state], width, style)
    emit.line("\n".join(blocks(top, Grid(width, 0, style).sentence(row[1], row[0]))))


def report(outcome: dict, as_json: bool) -> None:
    target = outcome["target"]
    if not target:
        fail("This folder is not a Tabstop project", "To see your projects, run tabstop.", code=2)
    if outcome.get("matches"):
        ambiguous("check", target, outcome["matches"], code=USAGE_ERROR)
    found = outcome.get("found")
    if found is None and outcome.get("on") and outcome.get("waiting"):
        # on with nothing recorded, but a waiting run may be filed here once it is checked
        found = proof.Proof(state="checking")
        outcome["name"] = outcome["on"]["project"]
    if found is not None and found.state == "checking" and not as_json:
        # its older runs wait for the background check, so no verdict can be given yet
        fail(
            "Older test runs are still being checked, so "
            f"{printable(outcome['name'])} has no verdict yet",
            "Run tabstop check again in a minute.",
            code=2,
        )
    if outcome.get("on_matches"):
        ambiguous("check", target, outcome["on_matches"], code=USAGE_ERROR)
    if found is None and outcome.get("on"):  # on, with nothing recorded: no edit, so exit 0
        if as_json:
            show_json(
                {"version": 1, "project": outcome["on"]["project"], **proof.as_json(proof.Proof())}
            )
        else:
            emit.line(is_on(outcome["on"]["project"]))
        return
    if found is None:
        unknown_project(
            "this folder" if outcome.get("here") else target,
            outcome.get("suggest", ""),
            code=USAGE_ERROR,
        )
    if as_json:
        show_json({"version": 1, "project": outcome["name"], **proof.as_json(found)})
    else:
        print_check(outcome["name"], found, outcome["note"])
    if proof.EXIT[found.state]:
        sys.exit(proof.EXIT[found.state])

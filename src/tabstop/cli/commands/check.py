"""`tabstop check`: whether a passing test run came after the last recorded Claude Code edit."""

import shlex
import sys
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
from tabstop.cli.snapshot import here_project
from tabstop.core import agentproof, proof, textclean
from tabstop.core import view as views
from tabstop.core.clock import at_stamp
from tabstop.render.facts import proof_text
from tabstop.render.prose import Doc, Fact, Point
from tabstop.render.text import printable
from tabstop.store import privacy, refs

USAGE_ERROR = 2
HELD = (
    "The turn under way is not counted until it ends, because you ignore a folder and it may "
    "come up."
)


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
            outcome["held"] = privacy.holding(ctx.db, project)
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


def print_check(name: str, found, note: str, held: bool = False) -> None:
    """The check's screen: a header that is the answer, what to do when it needs you, then a hint.

    With nothing, or only docs, edited it is one sentence.
    """
    doc = Doc(prose_width(), styler(emit.stdout()))
    row = proof_text(found, "")
    shown = printable(name)
    if row is None:
        lead = (
            f"Only docs were edited in {shown}"
            if found.only_docs
            else f"No edits are recorded for {shown}"
        )
        doc.paragraph(f"{lead}, so no test run is needed.")
        doc.hint(
            f"To see it, run tabstop status {shlex.quote(shown)}.",
            *(["Edits made by subagents are not counted here."] if note else []),
            *([HELD] if held else []),
        )
        emit.line(doc.render())
        return
    needs = row[0] == "!"
    value = proof.sentence(found)
    value = value[6:] if value.startswith("tests ") else value
    if found.state == "failed" and found.run_at:  # the failing test has a row of its own
        value = f"failed {at_stamp(found.run_at)}"
    facts = [Fact("tests", value, red=value.split(" on ")[0] if found.state == "failed" else "")]
    if found.state == "failed" and found.failed:
        names = textclean.clean(found.failed[0], "COMMAND")
        more = f" and {len(found.failed) - 1} more" if len(found.failed) > 1 else ""
        facts.append(Fact("test", names + more))
    facts.append(Fact("state", "needs you" if needs else "ok", red="needs you" if needs else ""))
    doc.header(shown, facts)
    if needs:
        again = "Run the tests again" if found.state == "failed" else "Run the tests"
        doc.section("Needs you", [Point(f"{again} before saying the work is done.")], needs=True)
    doc.hint(
        *(["Edits made by subagents are not counted here."] if note else []),
        *([HELD] if held else []),
    )
    emit.line(doc.render())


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
        print_check(outcome["name"], found, outcome["note"], outcome.get("held", False))
    if proof.EXIT[found.state]:
        sys.exit(proof.EXIT[found.state])

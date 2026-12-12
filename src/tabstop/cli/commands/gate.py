"""Record one gate through the same target and write guards as a to-do item."""

from datetime import datetime, timezone

from tabstop.cli.commands.todo import guarded, say, target_of
from tabstop.cli.output import fail
from tabstop.core import textclean
from tabstop.core.board import safe_link
from tabstop.store import gates


def gate(db, options) -> None:
    if options.gate not in gates.GATES:
        fail("That gate is not known", f"Choose from {', '.join(gates.GATES)}.")
    states = gates.STATES[:-1] if options.gate == "risk" else gates.STATES
    if options.state not in states:
        fail("That gate state is not known", f"Choose from {', '.join(states)}.")
    if not options.sha.strip():
        fail("A gate needs a commit sha", "Give --sha and the commit sha.")
    if not options.branch.strip():
        fail("A gate needs a branch", "Give the branch name.")
    where = target_of(db, options.project, "gate")
    link = safe_link(options.link or "")
    note = textclean.clean(options.note or "", "NOTE")
    guarded(
        db,
        where,
        gates.record,
        where.project,
        where.root,
        options.branch,
        options.gate,
        options.state,
        options.sha,
        link,
        note,
        datetime.now(timezone.utc),
    )
    say(
        f"Recorded {options.gate} {options.state} for {textclean.clean(where.name, 'LABEL')} "
        f"on {textclean.clean(options.branch, 'LABEL')}."
    )
    if options.link and not link:
        say("The link was dropped because it was not an unchanged HTTPS address.")

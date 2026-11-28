"""Helpers that keep a command's reads inside one authorized snapshot."""

import io
import os
import sys
from contextlib import redirect_stderr, redirect_stdout

from tabstop.cli import emit
from tabstop.cli.output import fail
from tabstop.core import projects
from tabstop.core import view as views
from tabstop.store import scope as store_scope


def visible_projects(db, seen) -> set[str]:
    """The projects whose words may show: every one the user did not shut out."""
    return views.not_shut_out(db, seen)


def in_view(db, row, shown: set[str]) -> bool:
    """Say whether a stored message may show.

    Its project must not be shut out and its folder must be one the snapshot authorized, or it has
    no project and Tabstop reads everything. A bare connection with no snapshot is judged by scope.
    """
    scope = store_scope.scope_folders(db)
    everything = projects.EVERYTHING in scope
    if "allowed_folders" in views.snapshot_tables(db):
        cwd = row["cwd"]
        known = bool(
            db.execute("SELECT 1 FROM allowed_folders WHERE cwd = ?", (cwd,)).fetchone()
        ) or (cwd == "" and everything)
        return known and (row["project"] in shown or (everything and not row["project"]))
    if everything:
        return row["project"] in shown or not row["project"]
    return row["project"] in shown and projects.event_in_scope(
        row["cwd"], scope, projects.snapshot_facts(db), db=db
    )


def who_of(row) -> str:
    """You, ai, or script: a prompt a script sent was never typed by the user."""
    return "script" if row["how"] == "script" else row["who"]


def capture(real) -> io.StringIO:
    """Return a buffer that reports the real stream's colour and encoding."""

    class Captured(io.StringIO):
        def isatty(self):
            return real.isatty()

        @property
        def encoding(self):  # type: ignore[override]  # the real stream's, not a stored one
            return real.encoding

        @property
        def errors(self):  # type: ignore[override]  # the real stream's, not a stored one
            return real.errors

    return Captured()


def in_snapshot(db, body, code: int = 1) -> None:
    """Run `body` inside one read snapshot and replay only the accepted run.

    Its stdout, stderr and ending (a SystemExit from `fail`, an UnknownRef, any other error) are
    held back until the user-command generations are rechecked on a fresh connection. If they
    changed it runs once more; if they changed again nothing reaches the person.
    """
    from tabstop.core import readctx, readtypes

    real_out, real_err = emit.stdout(), emit.stderr()
    held: dict = {}

    def build(_ctx):
        held.clear()
        out, err = capture(real_out), capture(real_err)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                body()
        except (SystemExit, Exception):
            held["ended"] = sys.exc_info()[
                1
            ]  # kept, not read: it is raised again, after acceptance, to the caller's own handlers
        held["out"], held["err"] = out.getvalue(), err.getvalue()
        return readtypes.Rendered(held["out"] + "\0" + held["err"] + "\0" + repr(held.get("ended")))

    delivery = readctx.read_surface(db, build)
    if delivery is None:
        fail("Something changed while this ran", "Nothing was shown. Run it again.", code=code)
    emit.replay(held["out"], held["err"], real_out, real_err)
    if "ended" in held:
        raise held["ended"]


def here_project(db) -> str:
    """Name the current folder's project the way a session there would have it."""
    root = projects.attribute(
        os.getcwd(), "", projects.snapshot_facts(db), db=db
    )  # inside a snapshot: its facts
    return projects.project_id(root) if root else ""

"""Keep a folder out of Tabstop."""

import os
from pathlib import Path

from tabstop.cli import emit
from tabstop.cli.output import fail, say, screen_width, styler
from tabstop.render import grid, text
from tabstop.store import connection, scope


def keep_out(folder: str) -> None:
    """Shut a folder out before anything else is read."""
    if not Path(folder).is_dir():
        fail(
            f"Tabstop found no folder at {text.home_path(folder)}",
            "Check the path, then run tabstop ignore <folder>.",
        )
    db = connection.connect()
    try:
        spelled = {os.path.realpath(folder), os.path.abspath(folder)}
        if spelled <= set(scope.ignored_paths(db)):
            say(
                text.printable(
                    f"{text.tilde(os.path.realpath(folder))} is already ignored. Nothing was "
                    "changed."
                )
            )
            return
        path = scope.ignore(db, folder)
    finally:
        db.close()
    items = [
        ("kept out", "for good, and nothing new from it is stored"),
        ("deleted", "turns read since Tabstop 0.6 that name it"),
        ("hidden", "older ones, to delete one run tabstop erase <id> first"),
        ("undo", "none"),
    ]
    shown = text.printable(text.tilde(str(path)))
    emit.line(grid.screen("ignore", [shown], items, "", screen_width(), styler(emit.stdout())))

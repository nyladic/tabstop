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
        if os.path.realpath(folder) in scope.ignored_paths(db):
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
        ("stored", "what was stored stops showing, to delete it run tabstop erase <id> first"),
        ("undo", "none"),
    ]
    shown = text.printable(text.tilde(str(path)))
    emit.line(grid.screen("ignore", [shown], items, "", screen_width(), styler(emit.stdout())))

"""Turn reading of Codex sessions on or off."""

import os

from tabstop.cli import emit
from tabstop.cli.output import screen_width, styler
from tabstop.core import textclean
from tabstop.render import grid, text
from tabstop.store import connection, paths


def install_codex(folder_too: bool = False) -> None:
    """Turn on reading of Codex CLI sessions for one Codex home.

    Which projects is still chosen with `tabstop install <folder>`. This touches no hooks and no
    file in the Codex home.
    """
    from tabstop.ingest import codex

    home = codex.default_home()
    db = connection.connect()
    try:
        codex.register_home(db, home)
        home = os.path.realpath(home)
    finally:
        db.close()
    items = [
        ("home", text.printable(text.tilde(home))),
        ("reads", "Codex's session list and, from your chosen projects, their sessions"),
        ("hooks", "none, so sessions are read when you run a tabstop command"),
        ("not read", "tests and file changes, which come from Claude Code sessions only"),
    ]
    if not folder_too:  # a folder turned on in the same command is already chosen
        items.append(("next", "choose projects with tabstop install <folder>"))
    closing = "To turn it off, run tabstop uninstall --codex."
    emit.line(
        grid.screen(
            "codex", ["reading is on"], items, closing, screen_width(), styler(emit.stdout())
        )
    )


def uninstall_codex() -> None:
    """Withdraw consent for the Codex home. What was stored stays; turning it on restores it."""
    from tabstop.ingest import codex

    db = connection.connect()
    try:
        home = codex.default_home()
        was_on = {home, os.path.realpath(home)} & {row["path"] for row in codex.consented_homes(db)}
        if was_on:
            codex.unregister_home(db, home)
        others = [row["path"] for row in codex.consented_homes(db)]
    finally:
        db.close()
    items = [
        ("home", text.printable(text.tilde(codex.default_home()))),
        ("kept", f"your notes stay in {text.tilde(str(paths.default_db_path().parent))}"),
    ]
    closing = ""
    if others:  # one uninstall turns off one home, so a home registered before stays on
        items += [("still on", text.printable(textclean.home(text.tilde(one)))) for one in others]
        closing = (
            "Another Codex home is still on. To turn one off, run it with TABSTOP_CODEX_HOME "
            "set to that folder, as in TABSTOP_CODEX_HOME=<folder> tabstop uninstall --codex."
        )
    said = "reading stopped" if was_on else "reading was already off"
    status = [said if not others else f"{said} for this home"]
    emit.line(grid.screen("codex", status, items, closing, screen_width(), styler(emit.stdout())))

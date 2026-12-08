"""Turn reading of Codex sessions on or off."""

import os
from pathlib import Path

from tabstop.cli import codex_trust, emit
from tabstop.cli.output import screen_width, styler
from tabstop.cli.settings import read_settings, without_ours, write_settings
from tabstop.core import textclean
from tabstop.core.projects import HOOK_MARK, hooks_have_ours
from tabstop.hooks.session import real_command
from tabstop.render import grid, text
from tabstop.store import connection, paths

# The three hooks, as Claude Code's install writes them. Codex's hooks.json has the same shape.
HOOKS = (("SessionStart", "hook", 15), ("UserPromptSubmit", "prompt", 5), ("Stop", "stop", 5))


HOOKS_SAID = {
    True: "removed from hooks.json, other hooks kept",
    False: "none of ours there",
    None: "hooks.json could not be read, so it was left alone",
}


def hooks_file(home: str) -> Path:
    """Codex's user hooks file, `$CODEX_HOME/hooks.json` (learn.chatgpt.com/docs/hooks)."""
    return paths.refuse_real_codex(Path(home) / "hooks.json")


def write_hooks(home: str) -> Path:
    """Add Tabstop's three hooks to the Codex home's hooks.json, keeping every other hook and key,
    and replacing an older Tabstop path. Returns the file."""
    path = hooks_file(home)
    retry = "tabstop install --codex"
    settings = read_settings(path, retry)
    hooks = without_ours(settings.get("hooks", {}))
    for event, command, seconds in HOOKS:
        line = f"{real_command()} {command} {HOOK_MARK}"
        hooks.setdefault(event, []).append(
            {"hooks": [{"type": "command", "command": line, "timeout": seconds}]}
        )
    settings["hooks"] = hooks
    write_settings(path, settings, None, retry)
    return path


def remove_hooks(home: str) -> bool:
    """Take Tabstop's hooks out of the Codex home's hooks.json and nothing else. A file left with
    no hooks and no other key is deleted, as it would not exist but for Tabstop. True when any
    hook of ours was there."""
    path = hooks_file(home)
    if not path.exists():
        return False
    settings = read_settings(path, "tabstop uninstall --codex", strict=False)
    if not hooks_have_ours(settings.get("hooks")):
        return False
    hooks = without_ours(settings["hooks"])
    if hooks:
        settings["hooks"] = hooks
    else:
        del settings["hooks"]
    if settings:
        write_settings(path, settings, None, "tabstop uninstall --codex")
    else:
        path.unlink()
    return True


def install_codex(folder_too: bool = False) -> None:
    """Turn on reading of Codex CLI sessions for one Codex home.

    Which projects is still chosen with `tabstop install <folder>`. It also adds Tabstop's three
    hooks to the home's hooks.json, which Codex runs only once the person has trusted them.
    """
    from tabstop.ingest import codex

    home = codex.default_home()
    db = connection.connect()
    try:
        file = write_hooks(
            os.path.realpath(home)
        )  # before consent, so a refused file turns nothing on
        codex.register_home(db, home)
        home = os.path.realpath(home)
    finally:
        db.close()
    shown = text.printable(text.tilde(str(file)))
    # Codex runs a hook only once trusted. Install is your own command at your own terminal, so
    # it records that trust for Tabstop's three hooks, as /hooks would, and for no other hook.
    trusted = codex_trust.trust(home) == codex_trust.TRUSTED
    items = [
        ("home", text.printable(text.tilde(home))),
        ("reads", "Codex's session list and, from your chosen projects, their sessions"),
        ("hooks", f"{shown}, trusted in Codex for Tabstop's three hooks only")
        if trusted
        else ("hooks", f"{shown}, not trusted by Codex yet"),
    ]
    if not trusted:
        items.append(("trust", codex_trust.ONE_LINE))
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
            codex.unregister_home(
                db, home
            )  # first, so a hooks file that fails never keeps reading on
        codex_trust.untrust(os.path.realpath(home))  # while hooks.json still names the hooks
        try:
            removed: bool | None = remove_hooks(os.path.realpath(home))
        except SystemExit:  # the file could not be read, and read_settings has said so
            removed = None
        others = [row["path"] for row in codex.consented_homes(db)]
    finally:
        db.close()
    items = [
        ("home", text.printable(text.tilde(codex.default_home()))),
        ("hooks", HOOKS_SAID[removed]),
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

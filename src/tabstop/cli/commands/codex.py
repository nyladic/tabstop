"""Turn reading of Codex sessions on or off."""

import os
import sys
from pathlib import Path

from tabstop.cli import codex_trust, coverage, emit
from tabstop.cli.output import screen_width, styler
from tabstop.cli.settings import read_settings, without_ours, write_settings
from tabstop.core import textclean
from tabstop.core.projects import HOOK_MARK, HOOKS, hooks_have_ours
from tabstop.hooks.session import real_command
from tabstop.render import grid, text
from tabstop.store import connection, paths

HOOKS_SAID = {
    True: "removed from hooks.json, other hooks kept",
    False: "none of ours there",
    None: "hooks.json could not be read, so it was left alone",
}


PLUGIN_HOOKS = "run by the Tabstop plugin in Codex, none written to hooks.json"


def hooks_file(home: str) -> Path:
    """Codex's user hooks file, `$CODEX_HOME/hooks.json` (learn.chatgpt.com/docs/hooks)."""
    return paths.refuse_real_codex(Path(home) / "hooks.json")


def write_hooks(home: str, by_plugin: bool = False) -> Path:
    """Add Tabstop's three hooks to the Codex home's hooks.json, keeping every other hook and key,
    and replacing an older Tabstop path. With `by_plugin` the Codex plugin runs the hooks, so none
    are added and an earlier copy of ours is taken out. Returns the file."""
    path = hooks_file(home)
    retry = "tabstop install --codex"
    settings = read_settings(path, retry)
    hooks = without_ours(settings.get("hooks", {}))
    for event, command, seconds in () if by_plugin else HOOKS:
        line = f"{real_command()} {command} {HOOK_MARK}"
        hooks.setdefault(event, []).append(
            {"hooks": [{"type": "command", "command": line, "timeout": seconds}]}
        )
    if hooks or settings.get("hooks") == {}:  # not left behind empty, unless it was the owner's
        settings["hooks"] = hooks
    else:
        settings.pop("hooks", None)
    if settings:
        write_settings(path, settings, None, retry)
    elif path.exists():
        path.unlink()  # it held only our hooks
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


def terminal() -> bool:
    """Whether a person is at a terminal, the only place trust is asked."""
    return sys.stdin.isatty()


def event_of(hook: dict) -> str:
    """The event a listed hook runs on, as Codex names it in the hook's key."""
    parts = str(hook.get("key") or "").rsplit(":", 3)
    return parts[1] if len(parts) == 4 else "hook"


def consent(hooks: list[dict]) -> bool:
    """Show the hooks to be trusted with their command lines, as Codex's own /hooks does, and ask.
    Only a y or yes answers it, and no answer is a no."""
    emit.line(
        "Tabstop has written its hooks to Codex's hooks.json. Codex runs a hook only after you "
        "trust it, and an answer of no leaves them written but not trusted."
    )
    for hook in hooks:
        emit.line(f"  {event_of(hook)}  {text.printable(str(hook.get('command')))}")
    try:
        answer = emit.ask("Trust these hooks in Codex? [y/N] ")
    except EOFError:
        emit.line()
        return False
    return answer.strip().lower() in ("y", "yes")


def trusted_after_asking(home: str) -> bool:
    """Whether Tabstop's hooks are trusted in Codex once install is done. Trust is recorded only
    after a person at a terminal has seen the hooks and said yes, so an agent can never trust them
    silently. Without a terminal, or with no answer, nothing is recorded."""
    due = codex_trust.waiting(home)
    if due is None:
        return False
    if not due:
        return codex_trust.state(home) == codex_trust.TRUSTED
    if not terminal() or not consent(due):
        return False
    result = codex_trust.trust(home, due)  # bound to the exact hooks that were shown
    if result == codex_trust.CHANGED:
        emit.line(
            "The hooks in Codex changed while you were asked, so nothing was trusted. "
            "Run tabstop install --codex again to see them and answer."
        )
    return result == codex_trust.TRUSTED


def install_codex(folder_too: bool = False, force_hooks: bool = False) -> None:
    """Turn on reading of Codex CLI sessions for one Codex home.

    Which projects is still chosen with `tabstop install <folder>`. It also adds Tabstop's three
    hooks to the home's hooks.json, which Codex runs only once the person has trusted them.
    """
    from tabstop.ingest import codex

    home = codex.default_home()
    home = os.path.realpath(home)  # the one home Tabstop selected, for the list and the file
    answer = coverage.Plugin(coverage.OFF) if force_hooks else coverage.codex_plugin(home)
    by_plugin = answer.state == coverage.ON  # when on, the plugin is the one source
    unknown = answer.state == coverage.UNKNOWN  # never read as off: no hooks are decided here
    db = connection.connect()
    try:
        file = hooks_file(home) if unknown else write_hooks(home, by_plugin)
        # written before consent, so a refused file turns nothing on
        codex.register_home(db, home)
        home = os.path.realpath(home)
    finally:
        db.close()
    shown = text.printable(text.tilde(str(file)))
    # Codex runs a hook only once trusted. Install shows Tabstop's three hooks and asks, as /hooks
    # does, and records trust for those and no other hook only when the person says yes.
    trusted = not (by_plugin or unknown) and trusted_after_asking(home)
    items = [
        ("home", text.printable(text.tilde(home))),
        ("reads", "Codex's session list and, from your chosen projects, their sessions"),
        ("hooks", f"none written, {answer.reason}")
        if unknown
        else ("hooks", PLUGIN_HOOKS)
        if by_plugin
        else ("hooks", f"{shown}, trusted in Codex for Tabstop's three hooks only")
        if trusted
        else ("hooks", f"{shown}, written but not trusted by Codex yet"),
    ]
    if unknown:
        items.append(
            (
                "hooks?",
                coverage.could_not_ask("Codex", answer.reason, "tabstop install --codex --hooks"),
            )
        )
    elif by_plugin:
        items.append(("trust", "In Codex, run /hooks and trust the plugin's three hooks."))
    elif not trusted:
        items.append(("trust", codex_trust.ONE_LINE))
    if not folder_too:  # a folder turned on in the same command is already chosen
        items.append(("next", "choose projects with tabstop install <folder>"))
    closing = "To turn it off, run tabstop uninstall --codex."
    emit.line(
        grid.screen(
            "codex", ["reading is on"], items, closing, screen_width(), styler(emit.stdout())
        )
    )


def trust_may_remain(home: str) -> bool:
    """Whether the home's config.toml holds trust entries, which Codex alone could not be asked to
    take back."""
    try:
        return "hooks.state" in (Path(home) / "config.toml").read_text(errors="replace")
    except OSError:
        return False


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
        hooks_file = os.path.join(os.path.realpath(home), "hooks.json")
        # while hooks.json still names the hooks, and only for a home that ever had any
        left = (
            codex_trust.untrust(os.path.realpath(home))
            if was_on or os.path.exists(hooks_file)
            else 0
        )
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
        *(
            [
                (
                    "trust",
                    "Codex was not asked, so trust may stay in config.toml. Remove it in /hooks",
                )
            ]
            if left is None and trust_may_remain(os.path.realpath(home))
            else []
        ),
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

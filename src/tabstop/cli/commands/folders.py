"""`tabstop folders`: where Tabstop is turned on."""

from pathlib import Path

from tabstop.cli import codex_trust, coverage, emit
from tabstop.cli.output import screen_width, show_json, styler
from tabstop.cli.settings import our_hook_lines, session_settings_files
from tabstop.core import projects, textclean
from tabstop.render import grid, text
from tabstop.store import connection
from tabstop.store import scope as store_scope

NONE = "No folders are on. To turn one on, run tabstop install <folder>."
EVERY = (
    "The every-project install is on, so Tabstop reads every project except the ones you ignore. "
    "To turn it off, run tabstop uninstall --global."
)


def installed_named(db, name: str) -> list[dict]:
    """The installed folders a person means by `name`: the one whose path it is, else every one
    whose folder name it is (compared the way recorded projects are, by lower-cased name).

    More than one is a name two folders share.
    """
    found = installed(db)
    exact = [entry for entry in found if entry["folder"] == name]
    return exact or [e for e in found if e["project"].lower() == name.lower()]


def settle(db, roots: dict, target: str, project: str) -> tuple[str, dict | None, list[str]]:
    """Weigh recorded projects and installed folders together for the name a person typed.

    `roots` are the recorded projects a person may name (project to folder) and `project` the one
    the usual lookup found, or "". An exact path, installed or recorded, wins. Otherwise every
    distinct folder the name can mean, recorded or installed, counts, and two or more are
    ambiguous whether they have notes or not. Returns the project, the installed folder that has
    no notes yet (or None), and the folders the name is ambiguous between.
    """
    found = installed_named(db, target)
    exact = [entry for entry in found if entry["folder"] == target]
    if exact:
        recorded = projects.project_id(target)
        return (recorded, None, []) if recorded in roots else ("", exact[0], [])
    kept = [key for key, root in roots.items() if root == target]
    if kept:
        return kept[0], None, []
    named_roots = {root for root in roots.values() if projects.base_name(root) == target.lower()}
    if project and roots.get(project):
        named_roots.add(roots[project])
    folders = named_roots | {entry["folder"] for entry in found}
    if (
        len(folders) > 1 and folders != named_roots
    ):  # recorded projects alone are named by the lookup
        return "", None, sorted(folders)
    if project:
        return project, None, []
    return "", (found[0] if found else None), []


def installed(db) -> list[dict]:
    """Every folder Tabstop is on for, oldest install first, with its settings and worktrees."""
    rows = db.execute(
        "SELECT path FROM read_scope WHERE path != ? ORDER BY at, path", (projects.EVERYTHING,)
    ).fetchall()
    found = []
    for row in rows:
        files = [
            str(path)
            for path in dict.fromkeys(
                path
                for one in store_scope.install_folders(db, row["path"])
                for path in session_settings_files(one)
            )
            if our_hook_lines(path)  # a file is shown only when it really holds our hooks
        ]
        answer = coverage.claude_plugin(row["path"], shared=True)
        found.append(
            {
                "project": textclean.folder_name(row["path"]),
                "folder": row["path"],
                "plugin": answer.state,
                "plugin_reason": answer.reason,
                "settings": files[0] if files else None,
                "settings_more": files[1:],
                "worktrees": sorted(projects.worktrees(row["path"])),
            }
        )
    return found


def everything_on(db) -> bool:
    """Whether the every-project (global) install is on, which reads every folder."""
    row = db.execute("SELECT 1 FROM read_scope WHERE path = ?", (projects.EVERYTHING,)).fetchone()
    return bool(row)


def codex_homes(db) -> list[dict]:
    """Each Codex home Tabstop reads, with the hooks.json `tabstop install --codex` wrote to it, or
    None when no hook of ours is there."""
    found = []  # the homes status walks too, the selected one that is not on included
    for home, read in coverage.codex_homes_to_check(db):
        file = Path(home) / "hooks.json"
        ours = coverage.codex_hooks_have_ours(home)
        answer = coverage.codex_plugin(home)
        trust = codex_trust.UNKNOWN if ours else None  # folders starts nothing, so none asked
        found.append(
            {
                "home": home,
                "read": read,
                "plugin": answer.state,
                "plugin_reason": answer.reason,
                "hooks": str(file) if ours else None,
                "trust": trust,
            }
        )
    return found


def folders(as_json: bool, everything: bool = False) -> None:
    """Print the installed folders, each with a count of its worktrees, or with `everything`
    every worktree too. Nothing is written and no model runs."""
    db = connection.connect()
    try:
        found = installed(db)
        every = everything_on(db)
        codex = codex_homes(db)
    finally:
        db.close()
    if as_json:
        show_json({"version": 1, "everything": every, "folders": found, "codex": codex})
    elif not found and not codex:
        emit.line("\n".join(grid.wrapped(EVERY if every else NONE, screen_width())))
    else:
        text_ = screen(found, everything, codex)
        if every:
            text_ += "\n\n" + "\n".join(grid.wrapped(EVERY, screen_width()))
        emit.line(text_)


def trust_said(trust: str) -> str:
    """What Codex's trust for our hooks is, and the one step when they are not trusted."""
    if trust == codex_trust.TRUSTED:
        return "trusted in Codex"
    if trust == codex_trust.NOT_YET:
        return f"Codex hooks not trusted yet. {codex_trust.ONE_LINE}"
    if trust == codex_trust.NOT_LISTED:
        return "Codex does not list Tabstop's hooks for this home, run tabstop install --codex"
    return "not checked here, run tabstop install --codex or /hooks in Codex to see it"


def screen(  # noqa: PLR0912 (one screen, one row per fact)
    found: list[dict], everything: bool = False, codex: list[dict] | None = None
) -> str:
    width = screen_width()
    codex = codex or []
    column = grid.name_column(
        [entry["project"] for entry in found] + ["codex"] * bool(codex), width
    )
    lay = grid.Grid(width, column, styler(emit.stdout()))
    lines = []
    for entry in found:
        name = grid.project_name(entry["project"], column)
        shown = [file for file in [entry["settings"], *entry["settings_more"]] if file]
        for number, file in enumerate(shown):
            lines += lay.path_row("hooks", text.tilde(file), name=name if not number else "")
        if entry["plugin"] == coverage.ON:
            lines += lay.row(
                "plugin", "the Tabstop plugin runs the hooks", name="" if shown else name
            )
        elif entry["plugin"] == coverage.UNKNOWN:
            lines += lay.row(
                "plugin", f"could not check, {entry['plugin_reason']}", name="" if shown else name
            )
        if not shown and entry["plugin"] == coverage.OFF:
            lines += lay.row("hooks", "none", name=name)
        if not everything and entry["worktrees"]:
            count = f"{len(entry['worktrees'])}, listed by tabstop folders --all"
            lines += lay.row("worktrees", count, name=name)
            continue
        lines += [
            line
            for tree in entry["worktrees"]
            for line in lay.path_row("worktree", text.tilde(tree), name=name)
        ]
    for number, home in enumerate(codex):
        name = "codex" if not number else ""
        lines += lay.path_row("home", text.tilde(home["home"]), name=name)
        if not home["read"]:
            lines += lay.row(
                "reading", "off here, run tabstop install --codex to turn it on", name=""
            )
        if home["plugin"] == coverage.ON:
            lines += lay.row("plugin", "the Tabstop plugin runs the hooks", name="")
        elif home["plugin"] == coverage.UNKNOWN:
            lines += lay.row("plugin", f"could not check, {home['plugin_reason']}", name="")
        if home["hooks"]:
            lines += lay.path_row("hooks", text.tilde(home["hooks"]), name="")
            lines += lay.row("trust", trust_said(home["trust"]), name="")
        elif home["plugin"] == coverage.OFF:
            lines += lay.row("hooks", "none of ours", name="")
    trees = sum(len(entry["worktrees"]) for entry in found)
    facts = [f"{len(found)} installed", *([text.counted(trees, "worktree")] if trees else [])]
    if codex:
        facts.append(f"{len(codex)} Codex home{'s' if len(codex) > 1 else ''}")
    top = grid.title("folders", facts, width, lay.style)
    return "\n".join(grid.blocks(top, lines))

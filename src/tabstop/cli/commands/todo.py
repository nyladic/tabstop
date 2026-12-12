"""`tabstop todo` keeps a small list for a project, and `tabstop add` records a status note. Both
are plain commands for a person or an agent. No model is called and no transcript is read."""

import os
import shlex
from dataclasses import dataclass
from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.commands.edit import agreed
from tabstop.cli.output import ambiguous, fail, prose_width, show_json, styler, unknown_project
from tabstop.cli.snapshot import here_project, in_snapshot
from tabstop.core import projects, todorules
from tabstop.core import view as views
from tabstop.core.viewprojects import shut_out
from tabstop.render import text
from tabstop.render import todo as render
from tabstop.store import addnote, scope, todos
from tabstop.store.scope import ignored_paths
from tabstop.store.transactions import writing

ACTIONS = ("add", "done", "reopen", "edit", "remove")
NEEDS = {"add": 1, "done": 1, "reopen": 1, "edit": 2, "remove": 1}
FORMS = {
    "add": 'tabstop todo add "text"',
    "done": "tabstop todo done <id>",
    "reopen": "tabstop todo reopen <id>",
    "edit": 'tabstop todo edit <id> "text"',
    "remove": "tabstop todo remove <id>",
}


@dataclass(frozen=True)
class Target:
    project: str
    name: str
    root: str


def find_target(db, name: str, command: str = "todo") -> Target:
    """The project a command is about: the one named, or the current folder's."""
    seen = views.view(db, datetime.now(timezone.utc))
    if not name:
        project = here_project(db)
        root = seen.roots.get(project) or projects.attribute(
            os.getcwd(), "", projects.snapshot_facts(db), db=db
        )
        if not project:
            fail("This folder is not a Tabstop project", "To see your projects, run tabstop.")
        if (root and projects.is_ignored(root, ignored_paths(db))) or projects.is_ignored(
            os.getcwd(), ignored_paths(db)
        ):
            unknown_project("this folder")  # an ignored folder is as good as unknown
        if project not in seen.roots and not projects.event_in_scope(
            root, scope.scope_folders(db), projects.snapshot_facts(db), db=db
        ):
            fail(
                "Tabstop is not on for this folder",
                "To turn it on, run tabstop install --here in your own terminal.",
            )
    else:
        project, root = named_project(db, seen, name, command)
    shown = seen.names.get(project) or projects.base_name(root)
    return Target(project, shown, root)


def named_project(db, seen, name: str, command: str = "todo") -> tuple[str, str]:
    """The project and folder a name means, weighing recorded projects and installed folders
    together as every other command does. A name two folders share is refused until a path is
    given, and a folder that is ignored, or outside the scope, is never a target."""
    from tabstop.cli.commands.folders import settle

    project, matches = views.resolve(db, seen, name)
    flag = "" if command == "gate" else "--project"
    if matches:
        ambiguous(command, name, matches, flag=flag)
    named = dict(views.visible_roots(db, seen))
    project, found, same = settle(db, named, name, project)
    if same:
        ambiguous(command, name, same, flag=flag)
    root = found["folder"] if found else seen.roots.get(project, "")
    if not project and not found:
        unknown_project(name, views.did_you_mean(db, seen, name), command=command)
    if found and shut_out(
        root, ignored_paths(db), scope.scope_folders(db), projects.snapshot_facts(db), db=db
    ):
        unknown_project(name, command=command)  # an ignored folder is as good as unknown
    return project or projects.project_id(root), root


def target_of(db, name: str, command: str = "todo") -> Target:
    """Resolve the project inside one snapshot, so a folder that was just shut out is refused."""
    held: dict = {}

    def body():
        held["target"] = find_target(db, name, command)

    in_snapshot(db, body, code=2)
    return held["target"]


def still_on(db, where: Target) -> None:
    """Refuse when the folder was shut out after the target was resolved. A reader calls it where
    it returns data, a writer inside its transaction."""
    if where.root and shut_out(
        where.root,
        ignored_paths(db),
        scope.scope_folders(db),
        projects.snapshot_facts(db),
        db=db,
    ):
        fail(
            f"{text.printable(where.name)} is no longer a Tabstop project",
            "Nothing was changed.",
            code=2,
        )


def read_if_on(db, where: Target, read):
    """Run a read in the same transaction as the check that the folder is still on, so what is
    returned was read under the authorization that was checked."""
    own = not db.in_transaction
    if own:
        db.execute("BEGIN")
    try:
        still_on(db, where)
        return read()
    finally:
        if own and db.in_transaction:
            db.execute("ROLLBACK")


def guarded(db, where: Target, write, *args, **kwargs):
    """Run a write only if the folder is still on and not ignored. The check and the write share
    one transaction, so a folder another process shuts out after the target was resolved is never
    written to."""
    with writing(db):
        still_on(db, where)
        try:
            return write(db, *args, **kwargs)
        except todos.UnknownTodo:  # the exception's text is never shown
            fail("That to-do item is gone", "Nothing was changed.", code=2)


def say(line: str, hint: str = "") -> None:
    """One sentence in format D, then an optional grey line, wrapped at the screen width."""
    emit.line(render.confirm(line, hint, prose_width(), styler(emit.stdout())))


def refuse(what: str, why: str) -> None:
    fail(f"{what} was refused because {why}", "Nothing was stored.")


def todo(db, options, as_json: bool) -> None:
    words = list(options.words or [])
    action = words.pop(0) if words else ""
    if action and action not in ACTIONS:
        fail(
            f"Tabstop todo has no action {text.printable(action)}",
            f"Choose from {', '.join(ACTIONS)}.",
        )
    if action and len(words) != NEEDS[action]:
        fail(f"{action} needs {FORMS[action]}", "Put the text in quotes.")
    if options.yes and action != "remove":
        fail("--yes goes with tabstop todo remove", "")
    if options.done and action:
        fail("--done goes with tabstop todo and no action", "")
    where = target_of(db, options.project or "")
    now = datetime.now(timezone.utc)
    if not action:
        show_list(db, where, now, as_json, options.done)
        return
    if action == "add":
        add_item(db, where, words[0], now, as_json)
        return
    ident = words[0]
    try:
        item = read_if_on(db, where, lambda: todos.get(db, where.project, ident))
    except todos.UnknownTodo:
        fail(
            f"{where.name} has no to-do item {text.printable(ident)}",
            f"To see them, run tabstop todo --project {shlex.quote(where.name)}"
            if options.project
            else "To see them, run tabstop todo.",
        )
    change_item(db, where, action, item, words[1:], now, as_json, options.yes)


def show_list(db, where: Target, now: datetime, as_json: bool, with_done: bool) -> None:
    items = read_if_on(db, where, lambda: todos.listing(db, where.project, with_done))
    recent, older = render.split(items, now)
    if as_json:
        show_json(
            {
                "version": 1,
                "project": where.name,
                "todo": [render.item_data(i) for i in recent],
                "older": [render.item_data(i) for i in older],
                **({"done": [render.item_data(i) for i in items if i.done]} if with_done else {}),
            }
        )
        return
    emit.line(
        render.listing(where.name, items, now, prose_width(), styler(emit.stdout()), with_done)
    )


def add_item(db, where: Target, raw: str, now: datetime, as_json: bool) -> None:
    clean, why = todorules.item_text(raw)
    if why:
        refuse("That item", why)
    ident = guarded(db, where, todos.add, where.project, clean, todorules.who(), now)
    if as_json:
        show_json(
            {
                "version": 1,
                "project": where.name,
                "added": render.item_data(todos.get(db, where.project, ident)),
            }
        )
        return
    say(
        f"Added {ident} to {text.printable(where.name)}'s to do list.",
        f"Close it with tabstop todo done {ident}.",
    )


def confirmed(described: str, yes: bool, as_json: bool) -> bool:
    """Ask before a remove. With --json the question goes to stderr, so stdout holds one document
    whatever the answer is."""
    return agreed("remove", described, yes, ", for good", on_stderr=as_json)


def change_item(db, where, action, item, rest, now, as_json, yes) -> None:
    if action == "remove":
        described = f"{item.id}, {text.printable(todorules.with_stop(item.text)).rstrip('.')}"
        if not confirmed(described, yes, as_json):
            if as_json:
                show_json(
                    {
                        "version": 1,
                        "project": where.name,
                        "action": action,
                        "removed": False,
                        "item": render.item_data(item),
                    }
                )
            return
        try:
            guarded(db, where, todos.remove, where.project, item.id, item.text)
        except todos.Changed:
            fail(
                f"{item.id} changed while you were answering",
                "Nothing was removed. Look at it again with tabstop todo.",
                code=2,
            )
        said = (f"Removed {item.id} for good.", "")
    elif action == "edit":
        clean, why = todorules.item_text(rest[0])
        if why:
            refuse("That text", why)
        item = guarded(db, where, todos.change, where.project, item.id, now, text=clean)
        said = (f"Changed {item.id}, {text.printable(todorules.with_stop(item.text))}", "")
    elif action == "done":
        item = guarded(
            db, where, todos.change, where.project, item.id, now, done_at=now.isoformat()
        )
        said = (
            f"Closed {item.id}, {text.printable(todorules.with_stop(item.text))}",
            f"Undo with tabstop todo reopen {item.id}.",
        )
    else:
        item = guarded(db, where, todos.change, where.project, item.id, now, done_at=None)
        said = (
            f"Reopened {item.id}, {text.printable(todorules.with_stop(item.text))}",
            f"Close it with tabstop todo done {item.id}.",
        )
    if as_json:
        done = {"removed": True} if action == "remove" else {}
        show_json(
            {
                "version": 1,
                "project": where.name,
                "action": action,
                **done,
                "item": render.item_data(item),
            }
        )
        return
    say(*said)


def add(db, options, as_json: bool) -> None:
    """`tabstop add [type] "text"`."""
    words = list(options.words)
    if len(words) > 2:
        fail(
            "Tabstop add takes a type and the text in quotes",
            'For example tabstop add rule "Never push on Friday".',
        )
    note_type = "now"
    if len(words) == 2:
        note_type = words.pop(0)
        if note_type not in todorules.NOTE_TYPES:
            fail(
                f"{text.printable(note_type)} is not a note type",
                f"Choose from {', '.join(todorules.NOTE_TYPES)}.",
            )
    clean, why = todorules.note_text(words[0], note_type)
    if why:
        refuse("That note", why)
    where = target_of(db, options.project or "", "add")
    if not where.root:
        fail("Tabstop has no folder for that project", "Nothing was stored.")
    ident = guarded(
        db,
        where,
        addnote.record,
        where.root,
        note_type,
        clean,
        todorules.who(),
        datetime.now(timezone.utc),
    )
    if as_json:
        show_json(
            {
                "version": 1,
                "project": where.name,
                "added": {"id": ident, "type": note_type, "text": clean},
            }
        )
        return
    say(f"Added {note_type} {ident} to {text.printable(where.name)}.")

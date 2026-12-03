"""The to-do list and the added note, laid out as format D: a bold name, short facts with grey
labels, headings with numbered points, and a grey hint at the end."""

from datetime import date, datetime

from tabstop.core.todorules import is_older, with_stop
from tabstop.render import text
from tabstop.render.prose import Doc, Fact, Point
from tabstop.store import todos
from tabstop.store.todos import Todo

NOTHING = 'Nothing is open. Add one with tabstop todo add "text".'
HINT = 'Close one with tabstop todo done <id>. Add one with tabstop todo add "text".'
MORE = "with tabstop todo"


def split(items: list[Todo], now: datetime) -> tuple[list[Todo], list[Todo]]:
    """Open items split into those worked on lately and those untouched for 14 days."""
    recent = [i for i in items if not i.done and not is_older(i.touched_at, now)]
    older = [i for i in items if not i.done and is_older(i.touched_at, now)]
    return recent, older


def point(item: Todo, today: date, closed: bool = False) -> Point:
    """One numbered point. The text wraps under its first word, and the day, who and ID follow it
    in grey, on the last line when they fit and on their own line when they do not."""
    when = item.done_at if closed and item.done_at else item.added_at
    tail = f"{text.day_word(when, today)} \u00b7 {item.who} \u00b7 {item.id}"
    return Point(with_stop(text.printable(item.text)), tail=tail)


def count_line(recent: int, older: int) -> str:
    return f"{recent}, and {older} older" if older else str(recent)


def listing(
    name: str, items: list[Todo], now: datetime, width: int, style=text.plain, with_done=False
) -> str:
    """`tabstop todo` for one project."""
    today = now.astimezone().date()
    recent, older = split(items, now)
    closed = [i for i in items if i.done] if with_done else []
    doc = Doc(width, style)
    facts = [Fact("open", count_line(len(recent), len(older)))]
    if with_done:
        facts.append(Fact("done", str(len(closed))))
    doc.header(f"{text.printable(name)} to do", facts)
    doc.section("To do", [point(i, today) for i in recent])
    doc.section("Older", [point(i, today) for i in older])
    doc.section("Done", [point(i, today, True) for i in closed])
    if recent or older:
        doc.hint(HINT)
    else:
        doc.paragraph(NOTHING)
    return doc.render()


def status_points(
    items: list[Todo], now: datetime, today: date, most: int | None = 3
) -> tuple[list[Point], str]:
    """The points of status's To do section, and the hint for those it leaves out."""
    recent, older = split(items, now)
    shown = recent if most is None else recent[:most]
    extra = [f"{len(recent) - len(shown)} more"] if len(recent) > len(shown) else []
    if older:
        extra.append(f"{len(older)} older")
    hint = f"{' and '.join(extra)} {MORE}." if extra else ""
    return [point(i, today) for i in shown], hint


def confirm(first: str, undo: str, width: int, style=text.plain) -> str:
    """The answer to a change, one sentence, then a grey line saying how to undo or carry on."""
    doc = Doc(width, style)
    doc.paragraph(first, dim_under=undo)
    return doc.render()


def overview_row(db, project: str, now: datetime) -> tuple | None:
    """The open count of one project's line in the overview, or None when nothing is open."""
    recent, older = split(todos.listing(db, project), now)
    return ("to do", count_line(len(recent), len(older))) if recent or older else None


def item_data(item: Todo) -> dict:
    return {
        "id": item.id,
        "text": item.text,
        "who": item.who,
        "done": item.done,
        "added": item.added_at,
        "touched": item.touched_at,
        "closed": item.done_at,
    }


def status_json(db, project: str, now: datetime) -> dict:
    """The keys status --json gains. The older items are only counted."""
    recent, older = split(todos.listing(db, project), now)
    return {"todo": [item_data(i) for i in recent], "todo_older": len(older)}


def only_todos(
    db, known: set[str], everything: bool = False, roots: dict[str, str] | None = None
) -> list[tuple[str, str, list[Todo]]]:
    """The folders Tabstop is on for that hold open items and no session notes, as (project,
    name, every open item, old ones too). A folder that is ignored is left out. `known` is every
    project the caller already lists, and `roots` their folders, so that two folders with one name
    are told apart by their parents. Test folders are left out unless `everything`."""
    from tabstop.core import projects
    from tabstop.core.viewprojects import display_names, shut_out
    from tabstop.store.scope import ignored_paths, scope_folders

    scope, ignored = scope_folders(db), ignored_paths(db)
    found = []
    for folder in scope:
        key = projects.project_id(folder) if folder != projects.EVERYTHING else ""
        if (
            not key
            or key in known
            or (not everything and projects.is_throwaway(folder))
            or shut_out(folder, ignored, scope, projects.snapshot_facts(db), db=db)
        ):
            continue
        if held := todos.listing(db, key):  # any open item, an old one too
            found.append((key, folder, held))
    names = display_names({**(roots or {}), **{key: folder for key, folder, _ in found}})
    return [(key, names[key], held) for key, _, held in found]


def only_screen(
    name: str, items: list[Todo], now: datetime, width: int, style=text.plain, full=False
) -> str:
    """Status for a folder that is on and holds to-do items but no session notes yet."""
    today = now.astimezone().date()
    points, more = status_points(items, now, today, None if full else 3)
    doc = Doc(width, style)
    recent, older = split(items, now)
    doc.header(text.printable(name), [Fact("open", count_line(len(recent), len(older)))])
    doc.section("To do", points)
    doc.hint(*([more] if more else []))
    return doc.render()

"""The to-do list's table. Each function is one command's write or read, and every write is one
transaction."""

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from .transactions import writing


@dataclass(frozen=True)
class Todo:
    id: str
    project: str
    text: str
    who: str
    added_at: str
    touched_at: str
    done_at: str | None

    @property
    def done(self) -> bool:
        return self.done_at is not None


class UnknownTodo(LookupError):
    """No item of this project has the ID."""


def _item(row: sqlite3.Row) -> Todo:
    return Todo(*(row[key] for key in Todo.__dataclass_fields__))


def new_id() -> str:
    return "t" + os.urandom(4).hex()


def add(db: sqlite3.Connection, project: str, text: str, who: str, now: datetime) -> str:
    """Add one open item and return its ID."""
    at = now.isoformat()
    with writing(db):
        while True:
            ident = new_id()
            if not db.execute("SELECT 1 FROM todos WHERE id = ?", (ident,)).fetchone():
                break
        db.execute(
            "INSERT INTO todos (id, project, text, who, added_at, touched_at, done_at) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL)",
            (ident, project, text, who, at, at),
        )
    return ident


def get(db: sqlite3.Connection, project: str, ident: str) -> Todo:
    row = db.execute(
        "SELECT * FROM todos WHERE project = ? AND id = ?", (project, ident.strip().lower())
    ).fetchone()
    if row is None:
        raise UnknownTodo(ident)
    return _item(row)


def listing(db: sqlite3.Connection, project: str, with_done: bool = False) -> list[Todo]:
    """The project's items, newest first. Closed ones only when asked for."""
    where = "" if with_done else " AND done_at IS NULL"
    return [
        _item(row)
        for row in db.execute(
            f"SELECT * FROM todos WHERE project = ?{where} ORDER BY added_at DESC, rowid DESC",
            (project,),
        )
    ]


def change(db: sqlite3.Connection, project: str, ident: str, now: datetime, **fields) -> Todo:
    """Set text or done_at on one item, moving touched_at, in one transaction."""
    with writing(db):
        item = get(db, project, ident)
        values = {"touched_at": now.isoformat(), **fields}
        sets = ", ".join(f"{name} = ?" for name in values)
        db.execute(f"UPDATE todos SET {sets} WHERE id = ?", (*values.values(), item.id))
        return get(db, project, item.id)


class Changed(Exception):
    """The item is not as the person was shown it."""


def remove(db: sqlite3.Connection, project: str, ident: str, shown: str | None = None) -> None:
    """Delete one item. With `shown`, the text the person confirmed, the delete happens only if
    the stored text is still that, checked in the same transaction."""
    with writing(db):
        item = get(db, project, ident)
        if shown is not None and item.text != shown:
            raise Changed(ident)
        db.execute("DELETE FROM todos WHERE id = ?", (item.id,))

"""Types, constants and small readers the read snapshot is built from."""

import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING

from tabstop.core.projects import Facts
from tabstop.core.slim import dataclass, field
from tabstop.core.viewprojects import display_names, project_table_all
from tabstop.core.viewtypes import Finding, Status
from tabstop.store import refs as store_refs
from tabstop.store.states import ActionState

if TYPE_CHECKING:
    from tabstop.core.readctx import ReadContext

Row = sqlite3.Row


@dataclass(frozen=True)
class Snapshot:
    rebuild_generation: int
    rebuilding: bool
    scope_generation: int
    ignore_generation: int
    top: int
    scope: tuple[str, ...]
    ignored: tuple[str, ...]


@dataclass(frozen=True)
class Seeds:
    project: str | None = None
    window: tuple[int, int] | None = None
    refs: frozenset[str] = frozenset()
    turn: tuple[str, int] | None = None
    actions_window: tuple[int, int] | None = None
    with_ancestry: bool = False


@dataclass
class ProjectMeta:
    roots: dict[str, str] = field(default_factory=dict)
    collisions: set[str] = field(default_factory=set)
    names: dict[str, str] = field(default_factory=dict)
    first_seen: dict[str, str] = field(default_factory=dict)


@dataclass
class Closure:
    subjects: list[dict]
    edges: list[dict]
    witnesses: list[dict]
    states: dict[str, ActionState]
    erased: set[str]
    meta: ProjectMeta
    uniq: dict = field(
        default_factory=dict, repr=False
    )  # ref -> its distinct records (identical copies counted once)
    colliding_refs: set = field(default_factory=set, repr=False)
    touched: frozenset = field(
        default_factory=frozenset, repr=False
    )  # every ref whose actions were read
    mark: int = field(
        default=0, repr=False
    )  # connection.total_changes when the action states were read
    turn_keys: frozenset = field(
        default_factory=frozenset, repr=False
    )  # (ref, identity) of the copies in a turn seed


@dataclass(frozen=True)
class Want:
    projects: frozenset[str] = frozenset()
    fresh_refs: frozenset[str] = frozenset()
    versions: bool = False
    unnoted: tuple[str, int, str] | None = None


@dataclass
class Reduced:
    statuses: list[Status]
    findings: list[Finding]
    replaced_by: dict[str, list[str]]
    closed: dict[str, list[str]]
    states: dict[str, ActionState]
    authorized: frozenset[str]
    names: dict[str, str]
    roots: dict[str, str]
    unnoted: bool | None = None


@dataclass
class Rendered:
    text: str
    on_emit: Callable[[], None] | None = None
    commit: Callable[[], None] | None = None


@dataclass(frozen=True)
class Delivery:
    text: str
    top: int
    rebuild_generation: int
    on_emit: Callable[[], None] | None
    commit: Callable[[], None] | None


IDX = "INDEXED BY events_first_seen"
AUTH = store_refs.AUTHORIZED_NOTE
NOTE_FROM = "FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref"
CHUNK = 400


def _marks(items) -> str:
    return ",".join("?" * len(items))


def _chunks(items, size: int = CHUNK):
    items = list(items)
    for start in range(0, len(items), size):
        yield items[start : start + size]


def reduce_actions(rows) -> dict[str, ActionState]:
    """Reduce action rows (id, ref, at, action in id order) to each ID's state: the same rules as
    `action_states`, for a few refs.
    """
    states: dict[str, ActionState] = {}
    for row in rows:
        state = states.setdefault(row["ref"], ActionState())
        if state.erased:
            continue
        state.events.append((row["id"], row["at"], row["action"]))
        if row["action"] == "erase":
            state.erased = True
        elif row["action"] in ("forget", "unforget"):
            state.visible = row["action"] == "unforget"
        else:
            state.person_done = row["action"] == "done"
    return states


class LazyNames:
    """Display names, worked out only when a surface shows or compares one.

    Working them out costs one throwaway check per project.
    """

    def __init__(self, roots: dict[str, str]):
        self.roots = roots
        self._names: dict[str, str] | None = None

    @property
    def table(self) -> dict[str, str]:
        if self._names is None:
            self._names = display_names(self.roots)
        return self._names

    def get(self, key, default=None):
        return self.table.get(key, default)

    def __getitem__(self, key):
        return self.table[key]

    def __contains__(self, key):
        return key in self.table

    def __iter__(self):
        return iter(self.table)

    def __len__(self):
        return len(self.table)

    def items(self):
        return self.table.items()

    def keys(self):
        return self.table.keys()

    def values(self):
        return self.table.values()

    __hash__ = None  # type: ignore[assignment]

    def __eq__(self, other):
        return self.table == (other.table if isinstance(other, LazyNames) else other)


def _project_folders(db):
    """Yield each (project, cwd) of the unhidden events by seeking to the next one in the index."""
    project = db.execute(
        f"SELECT project FROM event_rows {IDX} WHERE hidden = 0 ORDER BY project LIMIT 1"
    ).fetchone()
    while project:
        project = project[0]
        cwd = db.execute(
            f"SELECT cwd FROM event_rows {IDX} WHERE hidden = 0 AND project = ? ORDER BY cwd "
            f"LIMIT 1",
            (project,),
        ).fetchone()
        while cwd:
            cwd = cwd[0]
            yield project, cwd
            cwd = db.execute(
                f"SELECT cwd FROM event_rows {IDX} "
                "WHERE hidden = 0 AND project = ? AND cwd > ? ORDER BY cwd LIMIT 1",
                (project, cwd),
            ).fetchone()
        project = db.execute(
            f"SELECT project FROM event_rows {IDX} "
            "WHERE hidden = 0 AND project > ? ORDER BY project LIMIT 1",
            (project,),
        ).fetchone()


def _extremes(db, project: str, cwd: str) -> tuple[str, str]:
    """The earliest and latest time of one folder's events, one extreme per query."""
    where = f"FROM event_rows {IDX} WHERE hidden = 0 AND project = ? AND cwd = ?"
    low = db.execute(f"SELECT MIN(at) {where}", (project, cwd)).fetchone()[0]
    high = db.execute(f"SELECT MAX(at) {where}", (project, cwd)).fetchone()[0]
    return low, high


class Meta(ProjectMeta):
    """Roots, collisions and names over authorized projects only, and first-seen / last-seen times
    found by index seeks, computed when first asked for.
    """

    def __init__(self, ctx: "ReadContext"):
        self.ctx = ctx
        self.roots, self.collisions, self.shut = project_table_all(
            ctx.db, list(ctx.snapshot.ignored), list(ctx.snapshot.scope), ctx.facts or Facts()
        )
        self.names = LazyNames(self.roots)  # type: ignore[assignment]  # a lazy dict-like
        self._pairs: dict[str, tuple[str, str]] | None = None

    def pairs(self) -> dict[str, tuple[str, str]]:
        """project -> (earliest, latest) time over unhidden events in allowed folders: one seek per
        (project, folder) pair, never a walk of its events.
        """
        if self._pairs is None:
            out: dict[str, tuple[str, str]] = {}
            for project, cwd in _project_folders(self.ctx.db):
                if cwd not in self.ctx.allowed:
                    continue
                low, high = _extremes(self.ctx.db, project, cwd)
                if project in out:
                    low, high = min(out[project][0], low), max(out[project][1], high)
                out[project] = (low, high)
            self._pairs = out
        return self._pairs

    @property
    def first_seen(self) -> dict[str, str]:  # type: ignore[override]  # computed on demand
        return {project: low for project, (low, _) in self.pairs().items()}

    @property
    def last_seen(self) -> dict[str, str]:
        return {project: high for project, (_, high) in self.pairs().items()}

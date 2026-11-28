"""Shared harness for the read-path tests.

* Tags: `@preserves` (green on legacy and on new code), `@api` (expected values from the oracle, red
until the new API exists) and `@new` (red on legacy). `python tests/tagrun.py preserves|api|new|all`
runs one group.
* READPATH_IMPL=legacy runs the product code under test as the `tabstop_legacy` package (proves
@preserves on legacy).
* READPATH_API=legacy swaps `readctx` for an adapter that answers from the legacy full view (proves
@api).
* Fixtures: `Case` (store in a temp dir, fake sessions, raw rows, scope), adversarial
shapes, `fields()`, `randomized()`.
* Fixtures never touch the real data folders: tests/clock.py guards them, stores live in temp dirs,
no model is called."""

try:  # pins the local zone to noon and guards the real store; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock
import contextlib
import importlib
import os
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
for path in (ROOT / "src", TESTS, TESTS / "legacy"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import outside
from fake import START, FakeSession

NOW = START + timedelta(hours=2)
MODE = os.environ.get("READPATH_IMPL", "current")
API_MODE = os.environ.get("READPATH_API", "real")
LONG_AGO = "2026-01-01T00:00:00+00:00"


# --------------------------------------------------------------------------------------------- tags


def _tag(name):
    def mark(item):
        if isinstance(item, type):
            for key, value in vars(item).items():
                if key.startswith("test") and callable(value) and not getattr(value, "tag", None):
                    value.tag = name
            item.tag = name
        else:
            item.tag = name
        return item

    return mark


preserves, api, new = _tag("preserves"), _tag("api"), _tag("new")


# ---------------------------------------------------------------------------------- implementations


# Where a module's names lived before the splits: the frozen legacy package keeps whole areas in
# one module, so a new-layout module name maps to the legacy module that holds the same code.
LEGACY_HOMES = (
    ("store.", "store.db"),
    ("render.", "render.output"),
    ("cli.", "cli.app"),
    ("hooks.", "hooks.claude"),
    ("core.view", "core.view"),
    ("core.testparse", "core.testruns"),
)


def home(E, dotted: str):
    """The module `<package>.<dotted>` that owns a name, or the legacy module holding that code."""
    if dotted == "render.delta" and E.package == "tabstop":
        return importlib.import_module("delta_oracle")  # the live module plus its test oracles
    try:
        return importlib.import_module(f"{E.package}.{dotted}")
    except ModuleNotFoundError:
        for prefix, legacy in LEGACY_HOMES:
            if dotted.startswith(prefix):
                return importlib.import_module(f"{E.package}.{legacy}")
        raise


def mark_delivered(db: sqlite3.Connection, session: str, seq: int) -> None:
    """Move a session's delivery cursor up to seq, as a hook's acknowledgement does. Never back."""
    db.execute(
        "INSERT INTO delivered (session, seq) VALUES (?, ?) ON CONFLICT(session) DO UPDATE SET "
        "seq = max(seq, excluded.seq)",
        (session, seq),
    )


def latest_per_command(runs: list[dict]) -> list[dict]:
    """The oracle for the SQL test summary: each displayed command's newest run with a result,
    newest first. `runs` is newest first."""
    found: dict[str, dict] = {}
    for run in runs:
        if run["result"] != "unclear" and run["shown"] not in found:
            found[run["shown"]] = run
    return list(found.values())


def cli_home(E, command: str):
    """The module holding a command's code: `cli.commands.<command>`, or the old single module."""
    return home(E, f"cli.commands.{command}")


def render_home(E, part: str):
    """The render module that holds a function's callers: `render.<part>`, or the old single
    module."""
    return home(E, f"render.{part}")


def hook_home(E, part: str):
    """The hook module that holds a function's callers: `hooks.<part>`, or the old single module."""
    return home(E, f"hooks.{part}")


class Modules(types.SimpleNamespace):
    """The modules under test. `E.<area>_<module>` (say `E.store_connection`) is the module that
    owns a name, resolved per layout by `home`; patch the module that looks the name up."""

    def __getattr__(self, name):
        area, _, module = name.partition("_")
        if not module or area not in {"store", "render", "cli", "hooks", "core", "ingest"}:
            raise AttributeError(name)
        return home(self, f"{area}.{module}")


def _load(package: str) -> Modules:
    def get(name):
        return importlib.import_module(f"{package}.{name}")

    return Modules(
        package=package,
        projects=get("core.projects"),
        view=get("core.view"),
        notes=get("core.notes"),
        testruns=get("core.testruns"),
        reader=get("ingest.reader"),
    )


_loaded: dict[bool, Modules] = {}


def impl(legacy: bool | None = None) -> Modules:
    """The modules under test: the current package, or the frozen legacy one (READPATH_IMPL=legacy
    or legacy=True)."""
    legacy = (MODE == "legacy") if legacy is None else legacy
    if legacy not in _loaded:
        found = _load("tabstop_legacy" if legacy else "tabstop")
        if legacy:  # the same patch tests/fake.py makes: a new store reads everything
            legacy_db = importlib.import_module("tabstop_legacy.store.db")
            real = legacy_db.upgrade_8

            def upgrade_8(db, fresh=False):
                real(db, fresh)
                if fresh:
                    legacy_db.add_scope(db, None)

            legacy_db.upgrade_8 = upgrade_8
        _loaded[legacy] = found
    return _loaded[legacy]


def legacy_conn(path) -> sqlite3.Connection:
    """A raw connection the reference package can read: it ignores columns and tables it does not
    know ."""
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def fields(status) -> tuple:
    """The comparison key of a status (Status equality ignores some of these)."""
    return tuple(
        getattr(status, name)
        for name in (
            "ref",
            "project",
            "type",
            "text",
            "target",
            "session",
            "at",
            "status",
            "turn",
            "seq",
            "version",
        )
    )


def finding_key(finding) -> tuple:
    return (finding.kind, finding.project, tuple(finding.refs), finding.detail)


def sorted_map(mapping: dict) -> list:
    return sorted(
        (key, sorted(value) if isinstance(value, (list, set, frozenset, tuple)) else value)
        for key, value in mapping.items()
    )


# ----------------------------------------------------------------------------------------- the Case


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds




class Case(unittest.TestCase):
    """A store in a temp dir that reads everything, fake sessions under a transcript root, and
    helpers to look at it."""

    legacy = None  # None follows READPATH_IMPL

    def setUp(self):
        self.E = impl(self.legacy)
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-read-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.db_path = self.dir / "store.db"
        self.owners = {}
        for other in {
            id(m): m for m in (self.E, impl(True), impl(False))
        }.values():  # the oracle package too: its real_owners walks the filesystem
            patch = mock.patch.object(
                other.projects, "real_owners", lambda name: list(self.owners.get(name, []))
            )
            patch.start()
            self.addCleanup(patch.stop)
        self.db = self.E.store_connection.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.E.projects.git_root.cache_clear()
        self.addCleanup(self.E.projects.git_root.cache_clear)
        self.sessions = []

    # building
    def session(self, sid="s1", cwd="/work/alpha", at=START) -> FakeSession:
        self.owners.setdefault(self.E.projects.slug(cwd), [cwd])
        fake = FakeSession(self.root, sid, cwd=cwd, folder=self.E.projects.slug(cwd), at=at)
        self.sessions.append(fake)
        return fake

    def read(self, db=None):
        self.E.store_reader.read_all(db or self.db, self.root, NOW)

    def project(self, cwd="/work/alpha") -> str:
        return self.E.projects.project_id(self.E.projects.attribute(cwd))

    def ref(self, kind, uuid, index=0) -> str:
        return self.E.notes.note_ref(kind, uuid, index)

    def talk(self, sid, cwd, *replies, uuids=None, at=START):
        """One session: each reply is a typed prompt then an AI reply holding the given note lines.
        Returns the reply uuids."""
        fake = self.session(sid, cwd, at=at)
        out = []
        for index, reply in enumerate(replies):
            fake.typed(f"{sid} step {index}")
            out.append(fake.ai(reply, uuid=(uuids[index] if uuids else None)))
        return out

    def scope_only(self, *folders):
        """Turn reading off for everything, then on for these folders (after the data was read, so
        rows stay stored)."""
        self.E.store_scope.remove_scope(self.db, None)
        for folder in folders:
            self.E.store_scope.add_scope(self.db, folder)

    def ignore(self, folder):
        self.E.store_scope.ignore(self.db, folder, NOW)

    def act(self, ref, action):
        return self.E.store_actions.record_action(self.db, ref, action, NOW)

    def sql(self, statement, *args):
        return self.db.execute(statement, args).fetchall()

    def fresh_store(self, name):
        """Start another empty store in the same case (for loops over shapes)."""
        self.db_path = self.dir / f"{name}.db"
        self.root = self.dir / f"root-{name}"
        self.root.mkdir()
        self.db = self.E.store_connection.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.sessions = []
        self.E.projects.git_root.cache_clear()
        if hasattr(
            self, "clock"
        ):  # a watcher already patched the env for the first store: follow this one
            os.environ.update(
                {"TABSTOP_DB": str(self.db_path), "TABSTOP_TRANSCRIPTS": str(self.root)}
            )

    # raw rows (schema-9 columns only, so they work before and after schema 10)
    def raw_event(
        self,
        session,
        ref,
        cwd,
        text="",
        turn=1,
        at="2026-11-01T10:00:00+00:00",
        how="reply",
        who="ai",
        root=None,
        hidden=0,
    ):
        root = cwd if root is None else root
        project = self.E.projects.project_id(root) if root else ""
        if root:
            self.db.execute(
                "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (root, project)
            )
        clock.stamp_raw_fixtures(
            self.db
            # moved stamping into the writers: a raw fixture row opts in to get seq and the folders
            # inventory
        )
        cur = self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, "
            "how, text, byte) VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
            (ref, session, project, root, cwd, turn, hidden, at, who, how, text),
        )
        if text:
            self.db.execute(
                "INSERT INTO events_search (rowid, text) VALUES (?, ?)", (cur.lastrowid, text)
            )
        return project

    def raw_note(
        self,
        session,
        event_ref,
        ref,
        kind,
        text,
        project,
        named="",
        target="",
        at="2026-11-01T10:00:00+00:00",
        position=0,
    ):
        self.db.execute(
            "INSERT INTO note_rows (session, event_ref, position, ref, project, named, type, "
            "text, target, at, seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                session,
                event_ref,
                position,
                ref,
                project,
                named,
                kind,
                text,
                target,
                at,
                self.E.store_meta.next_seq(self.db),
            ),
        )

    def late_note(self, session, cwd, ref, text, target="", at=LONG_AGO):
        """A note the reader loaded late: old `at`, a sequence above everything stored so far."""
        event = f"late-{ref}"
        project = self.raw_event(session, event, cwd, f"tabstop decided: {text}", at=at)
        self.raw_note(session, event, ref, "decided", text, project, target=target, at=at)
        return ref

    # looking
    def view(self, db=None):
        return self.E.view.view(db or self.db, NOW)

    def statuses(self, db=None) -> dict:
        return {s.ref: s for s in self.view(db).statuses}

    def kinds(self, db=None) -> list:
        return [f.kind for f in self.view(db).findings]

    def delivered(self, session):
        return self.E.store_meta.delivered_to(self.db, session)

    def deliver_all(self, session):
        mark_delivered(self.db, session, self.E.store_meta.max_seq(self.db))

    def changes(self, cwd, session, began="", also=()):
        """What the prompt hook adds for a session: the legacy `changes_since_last_turn`, which also
        acknowledges."""
        return self.E.render_delta.changes_since_last_turn(
            self.db, self.project(cwd), session, began, NOW, also
        )

    def other(self):
        """A second connection, as a writer committing between a reader's steps."""
        conn = self.E.store_connection.connect(self.db_path)

        def close():
            # created in a worker thread (a model-call hook): the thread that made it owns it
            with contextlib.suppress(sqlite3.ProgrammingError):
                conn.close()

        self.addCleanup(close)
        return conn

    def snapshot_digest(self) -> dict:
        """Every stored table's rows, for 'nothing was written' checks."""
        names = [
            r[0]
            for r in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE "
                "'events_search%' ORDER BY name"
            )
        ]
        return {
            name: sorted((tuple(r) for r in self.db.execute(f"SELECT * FROM {name}")), key=repr)
            for name in names
        }


# ------------------------------------------------------------------------------------------- shapes

SHAPES = (
    "cycle",
    "fork",
    "colliding-identical",
    "colliding-different",
    "cross-named",
    "wrong-project",
    "action-only",
    "late-note",
    "copy-across-turns",
    "revoked-witness",
    "hidden-witness",
    "init-empty-cwd",
    "forgotten-middle",
    "same-basename",
    "routing",
    "done-and-erased",
    "bad-targets",
)


def _shape_threads(case, shape, k, a, b, n, u, out):
    """Build the shapes about notes pointing at each other; None if it is not one of them."""
    if shape == "cycle":
        case.talk(
            f"cy{k}",
            a,
            f"tabstop open: A{k}, was: {n('open', 'b')}",
            f"tabstop open: B{k}, was: {n('open', 'a')}",
            uuids=[u("a"), u("b")],
        )
    elif shape == "fork":
        case.talk(
            f"fk{k}",
            a,
            f"tabstop decided: base{k}",
            f"tabstop decided: X{k}, was: {n('decided', 'r1')}",
            f"tabstop decided: Y{k}, was: {n('decided', 'r1')}",
            uuids=[u("r1"), u("r2"), u("r3")],
        )
    elif shape in ("colliding-identical", "colliding-different"):
        same = shape == "colliding-identical"
        case.talk(f"c1{k}", a, f"tabstop decided: shared{k}", uuids=[u("r1")])
        case.talk(
            f"c2{k}",
            a if same else b,
            f"tabstop decided: {'shared' if same else 'other'}{k}",
            uuids=[u("r1")],
        )
        case.talk(f"c3{k}", a, f"tabstop decided: after{k}, was: {n('decided', 'r1')}")
    elif shape == "cross-named":
        case.talk(f"cn{k}b", b, f"tabstop open: home{k}")
        case.talk(f"cn{k}a", a, f"tabstop[{Path(b).name}] open: for-b{k}")
    elif shape == "wrong-project":
        case.talk(f"wp{k}a", a, f"tabstop open: lives-in-a{k}", uuids=[u("t")])
        case.talk(f"wp{k}b", b, f"tabstop done: {n('open', 't')}")
    elif shape == "action-only":
        out["uuid"] = case.talk(f"ao{k}", a, f"tabstop open: act{k}", uuids=[u("t")])[0]
        case.read()
        case.deliver_all(f"ao{k}")
        out["ref"] = n("open", "t")
        case.act(out["ref"], "forget")
        return out
    elif shape == "late-note":
        case.talk(f"ln{k}", a, f"tabstop decided: old{k}", uuids=[u("r1")])
        case.read()
        case.deliver_all(f"ln{k}")
        case.late_note(
            f"ln{k}",
            a,
            f"d{k:08x}",
            f"late{k}",
            target=n("decided", "r1"),
            at="2026-11-01T10:00:00+00:00",
        )
        return out
    elif shape == "copy-across-turns":
        case.talk(f"ct{k}x", a, f"tabstop state: same{k}", uuids=[u("r1")])
        fake = case.session(f"ct{k}y", a)
        fake.typed("one")
        fake.typed("two")
        fake.ai(f"tabstop state: same{k}", uuid=u("r1"))
    else:
        return None
    return out


def _shape_scopes(case, shape, k, a, b, n, u, out):
    """Build the shapes about projects, scopes and actions; None if it is not one of them."""
    if shape == "revoked-witness":
        case.talk(f"rw{k}a", a, f"tabstop decided: mine{k}", uuids=[u("r1")])
        case.talk(f"rw{k}b", b, f"tabstop decided: theirs{k}", uuids=[u("r1")])
        case.talk(f"rw{k}c", a, f"tabstop decided: next{k}, was: {n('decided', 'r1')}")
        out["revoke"] = b
    elif shape == "hidden-witness":
        case.talk(f"hw{k}a", a, f"tabstop decided: mine{k}", uuids=[u("r1")])
        case.talk(f"hw{k}b", b, f"tabstop decided: theirs{k}", uuids=[u("r1")])
        case.talk(f"hw{k}c", a, f"tabstop decided: next{k}, was: {n('decided', 'r1')}")
        out["ignore"] = b
    elif shape == "init-empty-cwd":
        project = case.raw_event(f"in{k}", f"init-p{k}a", "", f"tabstop state: imported{k}", root=a)
        case.raw_note(f"in{k}", f"init-p{k}a", f"s{k:08x}", "state", f"imported{k}", project)
    elif shape == "forgotten-middle":
        case.talk(
            f"fm{k}",
            a,
            f"tabstop decided: a{k}",
            f"tabstop decided: b{k}, was: {n('decided', 'a')}",
            f"tabstop decided: c{k}, was: {n('decided', 'b')}",
            uuids=[u("a"), u("b"), u("c")],
        )
        out["forget"] = n("decided", "b")
    elif shape == "same-basename":
        first, second = f"/w{k}1/shop{k}", f"/w{k}2/shop{k}"
        case.talk(f"sb{k}1", first, f"tabstop state: one{k}", at=START + timedelta(days=2))
        case.talk(f"sb{k}2", second, f"tabstop[shop{k}] open: which{k}", at=START)
        case.talk(f"sb{k}3", a, f"tabstop[shop{k}] open: either{k}", at=START + timedelta(days=3))
    elif shape == "routing":
        case.talk(f"ro{k}", a, f"tabstop[nowhere{k}] open: lost{k}")
        pid = case.project(a)
        case.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (a + "-twin", pid)
        )  # two folders, one id
        case.talk(f"ro{k}t", a, f"tabstop[{pid}] open: twin{k}")
    elif shape == "done-and-erased":
        case.talk(
            f"de{k}",
            a,
            f"tabstop open: closes{k}",
            f"tabstop done: {n('open', 'o1')}",
            f"tabstop open: gone{k}",
            uuids=[u("o1"), u("d1"), u("o2")],
        )
        out["erase"] = n("open", "o2")
    elif shape == "bad-targets":
        case.talk(
            f"bt{k}",
            a,
            f"tabstop state: s{k}",
            f"tabstop done: o00000{k % 1000:03d}",
            f"tabstop decided: typed{k}, was: {n('state', 'st')}",
            uuids=[u("st"), u("d"), u("w")],
        )
    else:
        return None
    return out


def build_shape(case: Case, shape: str, k: int) -> dict:
    """Add one adversarial shape under names unique to k. Returns what a test needs: cwds, refs, the
    finding kinds / statuses it makes."""
    a, b = f"/work/p{k}a", f"/work/p{k}b"

    def n(kind, u, i=0):
        return case.ref(kind, f"{shape}{k}-{u}", i)

    def u(name):
        return f"{shape}{k}-{name}"

    out = {"a": a, "b": b, "shape": shape}
    for build in (_shape_threads, _shape_scopes):
        built = build(case, shape, k, a, b, n, u, out)
        if built is not None:
            return built
    raise KeyError(shape)


def randomized(case: Case, seed: int) -> dict:
    """Every adversarial shape at least once, in a seeded random order and with seeded extra
    traffic. Returns what was built."""
    rng = random.Random(seed)
    order = list(SHAPES)
    rng.shuffle(order)
    built = []
    for index, shape in enumerate(order):
        built.append(build_shape(case, shape, seed * 100 + index + 1))
        if rng.random() < 0.3:
            case.talk(
                f"x{seed}-{index}",
                built[-1]["a"],
                f"tabstop open: extra {rng.randint(0, 9)} {seed}",
            )
    case.read()
    for item in built:
        if "erase" in item:
            case.act(item["erase"], "erase")
        if "forget" in item:
            case.act(item["forget"], "forget")
        if "ignore" in item:
            case.ignore(item["ignore"])
    revoked = [item["revoke"] for item in built if "revoke" in item]
    if revoked:  # keep every other folder, drop the revoked ones
        keep = sorted(
            {cwd for (cwd,) in case.sql("SELECT DISTINCT cwd FROM event_rows WHERE cwd != ''")}
            - set(revoked)
            | {
                path
                for (path,) in case.sql("SELECT path FROM project_paths WHERE path LIKE '%-twin'")
            }
        )  # the routing shape's second folder stays in scope: an excluded path makes no collision
        case.scope_only(*keep)
    return {
        "shapes": built,
        "projects": sorted(
            {r[0] for r in case.sql("SELECT DISTINCT project FROM event_rows WHERE project != ''")}
        ),
    }


# ------------------------------------------------------------------------------- the API under test


class _LegacyContext:
    """READPATH_API=legacy: answers the read API from the legacy full view, to prove the @api tests
    are satisfiable."""

    def __init__(self, db, *, session="", _own_transaction=True, now=None):
        self.E, self.db, self.session, self.now = impl(True), db, session, now or NOW
        self.cursor = self.E.store_meta.delivered_to(db, session) if session else None
        self._view = None
        self.snapshot = types.SimpleNamespace(
            top=self.E.store_meta.max_seq(db),
            rebuild_generation=self.E.store_meta.meta_value(db, "rebuild_generation") or 0,
        )

    @property
    def full(self):
        if self._view is None:
            self._view = self.E.view.view(self.db, self.now)
        return self._view

    def close(self):
        pass

    def invalidate_actions(self):
        self._view = None


def _legacy_api() -> types.SimpleNamespace:
    E = impl(True)

    def project_statuses(ctx, project, *, _versions=True):
        seen = ctx.full
        statuses = [s for s in seen.statuses if s.project == project]
        refs = {s.ref for s in statuses}
        return types.SimpleNamespace(
            statuses=statuses,
            findings=[f for f in seen.findings if f.project == project or set(f.refs) & refs],
            replaced_by={k: v for k, v in seen.replaced_by.items() if k in refs},
            closed={k: v for k, v in seen.closed_by.items() if k in refs},
            states=seen.states,
            authorized=seen.authorized,
            names=seen.names,
            roots=seen.roots,
            unnoted=None,
        )

    def prompt_delta(ctx, project, session, began):
        cursor = ctx.cursor
        if cursor is None:
            cursor = (
                ctx.db.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM note_rows WHERE at <= ?", (began,)
                ).fetchone()[0]
                if began
                else ctx.snapshot.top
            )
        return types.SimpleNamespace(
            text=E.render_delta._changes(
                ctx.db, project, session, began, ctx.now, cursor, ctx.snapshot.top
            ),
            on_emit=None,
            commit=None,
        )

    def unnoted_turn(ctx, session, turn, project):
        return any(item[:3] == (session, turn, project) for item in ctx.full.unnoted)

    def gather(ctx, seeds):
        scope, ignored = E.store_scope.scope_folders(ctx.db), E.store_scope.ignored_paths(ctx.db)
        first = {}
        for row in ctx.db.execute(
            "SELECT project, cwd, MIN(at) AS at FROM event_rows WHERE hidden = 0 GROUP BY "
            "project, cwd"
        ):
            if E.projects.event_in_scope(row["cwd"], scope) and not E.projects.is_ignored(
                row["cwd"], ignored
            ):
                first[row["project"]] = min(first.get(row["project"], row["at"]), row["at"])
        refs = set(getattr(seeds, "refs", None) or ())
        if getattr(seeds, "project", None):
            refs |= {st.ref for st in ctx.full.statuses if st.project == seeds.project}
        by_ref = {st.ref: st for st in ctx.full.statuses}
        edge_refs = {st.ref for st in ctx.full.statuses if st.target in refs and st.ref not in refs}
        if getattr(seeds, "with_ancestry", False):
            frontier = set(refs)
            while frontier:
                frontier = (
                    {
                        by_ref[r].target
                        for r in frontier
                        if r in by_ref and by_ref[r].target in by_ref
                    }
                    - refs
                    - edge_refs
                )
                edge_refs |= frontier

        def row(r):
            return {"ref": r, "session": by_ref[r].session, "event_ref": "", "position": 0}

        return types.SimpleNamespace(
            meta=types.SimpleNamespace(first_seen=first),
            subjects=[row(r) for r in sorted(refs) if r in by_ref],
            edges=[row(r) for r in sorted(edge_refs)],
            witnesses=[],
            seeds=refs,
        )

    def reduce(ctx, closure, _want):
        seen = ctx.full
        statuses = [st for st in seen.statuses if st.ref in closure.seeds]
        return types.SimpleNamespace(
            statuses=statuses,
            findings=[f for f in seen.findings if set(f.refs) & closure.seeds],
            replaced_by=seen.replaced_by,
            closed=seen.closed_by,
            states=seen.states,
            authorized=seen.authorized,
            names=seen.names,
            roots=seen.roots,
            unnoted=None,
        )

    ReadContext = _LegacyContext
    ReadContext.gather = gather
    ReadContext.reduce = reduce
    return types.SimpleNamespace(
        ReadContext=ReadContext,
        project_statuses=project_statuses,
        prompt_delta=prompt_delta,
        unnoted_turn=unnoted_turn,
        Seeds=types.SimpleNamespace,
        Want=types.SimpleNamespace,
    )


def project_statuses(ctx, project, *, versions=True):
    """One project's reduced statuses: the reduction the full view is compared with."""
    from tabstop.core.readtypes import Seeds, Want

    closure = ctx.gather(Seeds(project=project, with_ancestry=versions))
    return ctx.reduce(closure, Want(projects=frozenset({project}), versions=versions))


class _ReadApi:
    """The read API's names, each read from the module that owns it. Only state the read context
    keeps itself (`on_render`) can be set; patch any other name on the module that looks it up."""

    OWNERS = (
        "core.readctx",
        "core.readdelta",
        "core.readtypes",
        "core.readgather",
        "core.readreduce",
        "store.meta",
    )

    project_statuses = staticmethod(project_statuses)

    def __getattr__(self, name):
        for module in self.OWNERS:
            found = importlib.import_module(f"tabstop.{module}")
            if name in vars(found):
                return vars(found)[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        module = importlib.import_module("tabstop.core.readctx")
        if name not in vars(module):
            raise AttributeError(f"patch {name} on the module that looks it up")
        setattr(module, name, value)


def readctx() -> types.SimpleNamespace:
    """The module under test for @api / @new tests of the read API."""
    if API_MODE == "legacy":
        return _legacy_api()
    return _ReadApi()


def oracle() -> types.SimpleNamespace:
    """The full-view oracle: src/ `view()`, or the legacy package while the adapter is in use."""
    return impl(API_MODE == "legacy")


class OpenSpy:
    """Count opens and bytes read of transcript files (*.jsonl) through builtins.open and io.open
    ."""

    def __init__(self):
        self.opens, self.read_bytes, self.paths = [], 0, set()

    def __enter__(self):
        import builtins

        spy, real = self, builtins.open

        class Counted:
            def __init__(self, file):
                self._file = file

            def __getattr__(self, name):
                return getattr(self._file, name)

            def __enter__(self):
                self._file.__enter__()
                return self

            def __exit__(self, *rest):
                return self._file.__exit__(*rest)

            def __iter__(self):
                for line in self._file:
                    spy.read_bytes += len(line)
                    yield line

            def read(self, *a):
                data = self._file.read(*a)
                spy.read_bytes += len(data)
                return data

            def readline(self, *a):
                data = self._file.readline(*a)
                spy.read_bytes += len(data)
                return data

        def opener(path, *a, **k):
            file = real(path, *a, **k)
            if isinstance(path, (str, Path)) and str(path).endswith(".jsonl"):
                self.opens.append(str(path))
                self.paths.add(str(path))
                return Counted(file)
            return file

        self.patches = [mock.patch("builtins.open", opener), mock.patch("io.open", opener)]
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *rest):
        for patch in self.patches:
            patch.stop()


def codex_store(case, texts=("please plan", "Planned.")):
    """A fake Codex home with one session in a real repository, registered and read through the
    implementation under test.
    Returns (cwd, user message ref). Needs tests/codexfake.py; env is restored by the case's
    cleanups."""
    import codexfake as cf

    codex = importlib.import_module(f"{case.E.package}.ingest.codex")
    cstore = importlib.import_module(f"{case.E.package}.store.codex_store")
    home = cf.make_home(case.dir)
    base = outside.make(".codexwork-")  # outside the temp dirs, which Tabstop treats as throwaway
    case.addCleanup(shutil.rmtree, base, True)
    work = base / "alpha"
    (work / ".git").mkdir(parents=True)
    env = mock.patch.dict(os.environ, {"TABSTOP_CODEX_HOME": str(home)})
    env.start()
    case.addCleanup(env.stop)
    cwd = str(work.resolve())
    records = [
        cf.context(cwd),
        cf.user_item(texts[0], "u1"),
        cf.agent_item(texts[1], "a1", "final_answer"),
    ]
    cf.session(home, 1, cwd, records)
    codex.register_home(case.db, str(home))
    cstore.read_all(case.db)
    ref = case.db.execute("SELECT ref FROM event_rows WHERE how = 'typed' LIMIT 1").fetchone()[0]
    return cwd, ref

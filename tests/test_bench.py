"""benchmark wiring and the growth tool. The benchmark itself, runs at night through
scripts/bench_read_path.py."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import shutil
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path

import readlib
from readlib import Case, new
from tabstop.cli.commands import show, status
from tabstop.core import readdelta
from tabstop.hooks import guard
from tabstop.hooks import session as hooks_session
from tabstop.render import delta, since
from tabstop.render import status as render_status
from tabstop.store.schema import SCHEMA_VERSION
from tabstop.store.schema import SCHEMA_VERSION as CURRENT_SCHEMA

ROOT = Path(__file__).resolve().parent.parent
LIVE_COPY = (
    Path.home() / ".local" / "share" / "tabstop-no-such-dir" / "copy.db"
)  # never exists; the scripts must refuse before looking


def refuses(script, *extra):
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), "--store", str(LIVE_COPY), *extra],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.returncode, done.stdout + done.stderr


class Bench(Case):
    @new
    def test_new_bench_entry_refuses_live_store(self):
        self.assertTrue(
            (ROOT / "scripts" / "bench_read_path.py").exists(), "scripts/bench_read_path.py exists"
        )
        code, text = refuses("bench_read_path.py")
        self.assertNotEqual(code, 0)
        self.assertIn("refusing", text)

    def seed_store(self):
        self.talk(
            "s1",
            "/work/alpha",
            "tabstop open: first",
            "tabstop decided: second, was: " + self.ref("open", "g-first"),
            "tabstop open: third",
            uuids=["g-first", "g-second", "g-third"],
        )
        self.talk("s2", "/work/beta", "tabstop decided: beta note")
        fake = self.session("s3", "/work/alpha")
        fake.typed("run tests")
        fake.tool_edit()
        self.read()
        refs = [r[0] for r in self.sql("SELECT ref FROM note_rows ORDER BY ref")]
        self.act(refs[0], "forget")
        self.act(refs[1], "done")
        ev = self.sql("SELECT ref FROM event_rows WHERE session = 's1' LIMIT 1")[0][0]
        self.sql(
            "INSERT INTO problems (session, event_ref, kind, detail, at) VALUES ('s1', ?, "
            "'changed-text', 'p1', '2026-11-01T10:05:00+00:00')",
            ev,
        )
        self.sql(
            "INSERT INTO problems (session, event_ref, kind, detail, at) VALUES ('s1', '', "
            "'bad-line', 'p2', '2026-11-01T10:05:00+00:00')"
        )
        self.sql(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
            "source, cwd, root) VALUES (?, 's1', 'tr1', ?, '2026-11-01T10:06:00+00:00', 'c', "
            "'passed', 'x', '/work/alpha', '/work/alpha')",
            self.project("/work/alpha"),
            ev,
        )
        columns = self.sql("PRAGMA table_info(pending_tests)")
        values = {c["name"]: (0 if "INT" in c["type"].upper() else "") for c in columns}
        values.update({"ref": "pt1", "session": "s1", "event_ref": ev})
        self.sql(
            f"INSERT INTO pending_tests ({','.join(values)}) VALUES "
            f"({','.join('?' * len(values))})",
            *values.values(),
        )
        self.deliver_all("s1")
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def referential(self, db):
        def q(sql):
            return db.execute(sql).fetchone()[0]

        return {
            "notes without their event": q(
                "SELECT count(*) FROM note_rows n LEFT JOIN event_rows e ON e.session = n.session "
                "AND e.ref = n.event_ref WHERE e.ref IS NULL"
            ),
            "dangling note targets": q(
                "SELECT count(*) FROM note_rows WHERE target != '' AND target NOT IN (SELECT ref "
                "FROM note_rows)"
            ),
            "dangling action refs": q(
                "SELECT count(*) FROM actions WHERE ref NOT IN (SELECT ref FROM note_rows) AND "
                "ref NOT IN (SELECT ref FROM event_rows)"
            ),
            "dangling problem refs": q(
                "SELECT count(*) FROM problems WHERE event_ref != '' AND event_ref NOT IN (SELECT "
                "ref FROM event_rows)"
            ),
            "dangling test event refs": q(
                "SELECT count(*) FROM test_runs WHERE event_ref NOT IN (SELECT ref FROM event_rows)"
            ),
            "dangling pending tests": q(
                "SELECT count(*) FROM pending_tests WHERE event_ref NOT IN (SELECT ref FROM "
                "event_rows)"
            ),
            "delivered without session": q(
                "SELECT count(*) FROM delivered WHERE session NOT IN (SELECT session FROM "
                "event_rows)"
            ),
        }

    def action_signatures(self, db, project=None):
        """One signature per session: the sorted (note text, type, text of the note it targets
        inside the same session, action on it) rows. Copies must reproduce
        each original session's signature exactly, so an action attached to a note of another copy
        changes two sessions' signatures."""
        query = (
            "SELECT n.session, n.text, n.type, COALESCE(t.text, ''), COALESCE(a.action, '') FROM "
            "note_rows n LEFT JOIN note_rows t ON t.ref = n.target AND t.session = n.session "
            "LEFT JOIN actions a ON a.ref = n.ref" + (" WHERE n.project = ?" if project else "")
        )
        by_session = {}
        for session, *rest in db.execute(query, (project,) if project else ()):
            by_session.setdefault(session, []).append(tuple(rest))
        return [tuple(sorted(rows)) for rows in by_session.values()]

    @new
    def test_grow_store_preserves_relations(self):  # both modes
        self.assertTrue(
            (ROOT / "scripts" / "grow_store.py").exists(), "scripts/grow_store.py exists"
        )
        self.seed_store()
        before = self.referential(self.db)
        meta = {
            r["key"]: r["value"]
            for r in self.sql("SELECT key, value FROM meta")
            if r["key"] in ("rebuild_generation", "scope_generation")
        }
        events = self.sql("SELECT count(*) FROM event_rows")[0][0]
        orig_refs = self.sql("SELECT count(DISTINCT ref) FROM note_rows")[0][0]
        linked = self.sql(
            "SELECT count(*) FROM note_rows n JOIN note_rows t ON t.ref = n.target AND t.session "
            "= n.session WHERE n.target != ''"
        )[0][0]
        actions = self.sql("SELECT count(*) FROM actions")[0][0]
        alpha_events = self.sql("SELECT count(*) FROM event_rows WHERE cwd = '/work/alpha'")[0][0]
        for mode in ("unrelated", "project"):
            out = self.dir / f"grown-{mode}.db"
            done = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "grow_store.py"),
                    "--store",
                    str(self.db_path),
                    "--out",
                    str(out),
                    "--factor",
                    "10",
                    "--mode",
                    mode,
                    "--project",
                    self.project("/work/alpha"),
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            self.assertEqual(done.returncode, 0, f"{mode}: {done.stderr[-300:]}")
            grown = self.E.store_connection.connect(out)
            self.addCleanup(grown.close)

            def count(sql, grown=grown):
                return grown.execute(sql).fetchone()[0]

            if mode == "unrelated":
                self.assertEqual(
                    count("SELECT count(*) FROM event_rows"), 10 * events, "exactly 10x"
                )
                self.assertEqual(
                    count(
                        "SELECT count(*) FROM event_rows WHERE cwd = '/work/alpha' AND session IN "
                        "('s1', 's3')"
                    ),
                    alpha_events,
                    "the requested project's own rows are unchanged in the unrelated mode",
                )
            else:
                self.assertEqual(
                    count(
                        "SELECT count(*) FROM note_rows WHERE project = ?"
                        if False
                        else "SELECT count(*) FROM note_rows WHERE session LIKE 's1%'"
                    ),
                    10 * 3,
                    "in-project growth multiplies the requested project's notes",
                )
            if mode == "unrelated":
                self.assertEqual(
                    count("SELECT count(DISTINCT ref) FROM note_rows"),
                    10 * orig_refs,
                    "every note ref is remapped to its own copy",
                )
                self.assertEqual(
                    count(
                        "SELECT count(*) FROM note_rows n JOIN note_rows t ON t.ref = n.target "
                        "AND t.session = n.session WHERE n.target != ''"
                    ),
                    10 * linked,
                    "every note target resolves inside its own copy",
                )
                self.assertEqual(
                    count("SELECT count(*) FROM actions"),
                    10 * actions,
                    "actions are copied with their remapped refs",
                )
            if mode == "unrelated":
                for what, orig, sql in (
                    (
                        "actions",
                        self.sql(
                            "SELECT count(DISTINCT a.ref) FROM actions a JOIN note_rows n ON "
                            "n.ref = a.ref"
                        )[0][0],
                        "SELECT count(DISTINCT a.ref) FROM actions a JOIN note_rows n ON n.ref = "
                        "a.ref",
                    ),
                    (
                        "event-level problems",
                        self.sql(
                            "SELECT count(*) FROM problems p JOIN event_rows e ON e.session = "
                            "p.session AND e.ref = p.event_ref"
                        )[0][0],
                        "SELECT count(*) FROM problems p JOIN event_rows e ON e.session = "
                        "p.session AND e.ref = p.event_ref",
                    ),
                    (
                        "test runs",
                        self.sql(
                            "SELECT count(*) FROM test_runs t JOIN event_rows e ON e.session = "
                            "t.session AND e.ref = t.event_ref"
                        )[0][0],
                        "SELECT count(*) FROM test_runs t JOIN event_rows e ON e.session = "
                        "t.session AND e.ref = t.event_ref",
                    ),
                    (
                        "pending tests",
                        self.sql(
                            "SELECT count(*) FROM pending_tests t JOIN event_rows e ON e.session "
                            "= t.session AND e.ref = t.event_ref"
                        )[0][0],
                        "SELECT count(*) FROM pending_tests t JOIN event_rows e ON e.session = "
                        "t.session AND e.ref = t.event_ref",
                    ),
                ):
                    self.assertEqual(
                        count(sql),
                        10 * orig,
                        f"{what} point into their own copy: each copy has its own, none points "
                        "back into the original",
                    )
            self.assertTrue(
                self.action_signatures(self.db), "precondition: the seed has actions on notes"
            )
            from collections import Counter

            project = self.project("/work/alpha")
            scoped = (
                None if mode == "unrelated" else project
            )  # in-project growth copies only the requested project's sessions
            want = Counter(
                {sig: 10 * n for sig, n in Counter(self.action_signatures(self.db, scoped)).items()}
            )
            have = Counter(self.action_signatures(grown, scoped))
            self.assertEqual(
                have,
                want,
                f"{mode}: each copy session holds exactly the original's (note text, type, "
                "target text, action) relationships, ten times over; an action misassigned to "
                "another copy changes a session's signature",
            )

            def own_session(sql, grown=grown):
                return grown.execute(sql).fetchone()[0]

            self.assertEqual(
                own_session(
                    "SELECT count(*) FROM problems p LEFT JOIN event_rows e ON e.session = "
                    "p.session AND e.ref = p.event_ref WHERE p.event_ref != '' AND e.ref IS NULL"
                ),
                0,
                f"{mode}: problems point into their own session",
            )
            self.assertEqual(
                own_session(
                    "SELECT count(*) FROM test_runs t LEFT JOIN event_rows e ON e.session = "
                    "t.session AND e.ref = t.event_ref WHERE e.ref IS NULL"
                ),
                0,
                f"{mode}: test runs point into their own session",
            )
            self.assertEqual(
                own_session(
                    "SELECT count(*) FROM pending_tests t LEFT JOIN event_rows e ON e.session = "
                    "t.session AND e.ref = t.event_ref WHERE e.ref IS NULL"
                ),
                0,
                f"{mode}: pending tests point into their own session",
            )
            self.assertEqual(
                own_session(
                    "SELECT count(*) FROM note_rows n JOIN note_rows t ON t.ref = n.target WHERE "
                    "n.target != '' AND t.session != n.session"
                ),
                0,
                f"{mode}: note targets stay inside their copy",
            )
            self.assertEqual(
                self.referential(grown),
                before,
                f"{mode}: every relation is preserved or remapped consistently",
            )
            self.assertEqual(
                {
                    r["key"]: r["value"]
                    for r in grown.execute("SELECT key, value FROM meta")
                    if r["key"] in meta
                },
                meta,
                f"{mode}: rebuild metadata is preserved",
            )
            self.assertGreaterEqual(count("SELECT count(*) FROM delivered"), 1)


class SourcesBySession(Case):
    """session_root looks a source up by session, which grew with history until the index
    existed."""

    PLAN = "SELECT current_root FROM sources WHERE session = ? ORDER BY read_at DESC LIMIT 1"

    def plan(self, db):
        return " ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + self.PLAN, ("s",)))

    @new
    def test_session_root_uses_an_index_not_a_scan(self):
        text = self.plan(self.db)
        self.assertIn("USING INDEX", text, text)
        self.assertNotIn("SCAN sources", text, text)

    @new
    def test_a_schema_10_store_without_the_index_gets_it_on_connect(self):
        self.db.execute("DROP INDEX IF EXISTS sources_session")
        self.assertNotIn(
            "USING INDEX", self.plan(self.db), "precondition: without the index the lookup scans"
        )
        self.db.commit()
        path = self.db_path
        self.db.close()
        again = self.E.store_connection.connect(path)
        self.addCleanup(again.close)
        self.assertEqual(
            again.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION,
            "the schema version did not move",
        )
        self.assertIn("USING INDEX", self.plan(again))

    @new
    def test_a_fresh_store_has_the_index_from_its_migration_and_connect_takes_no_write_for_it(self):
        import sqlite3

        path = self.dir / "fresh-index.db"
        statements = []
        real = sqlite3.connect

        def traced(*args, **kwargs):
            conn = real(*args, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn

        with unittest.mock.patch("sqlite3.connect", traced):
            first = self.E.store_connection.connect(path)
        self.addCleanup(first.close)
        self.assertTrue(
            any("sources_session" in q and "CREATE INDEX" in q for q in statements),
            "the schema-10 migration creates it",
        )
        self.assertNotIn(
            "sources_session",
            " ".join(q for q in statements if q.lstrip().upper().startswith("DROP")),
        )
        del statements[:]
        with unittest.mock.patch("sqlite3.connect", traced):
            second = self.E.store_connection.connect(path)
        self.addCleanup(second.close)
        self.assertFalse(
            [q for q in statements if "sources_session" in q and "CREATE" in q.upper()],
            "an existing index is checked by a read, never re-created",
        )

    @new
    def test_the_action_indexes_exist_on_a_fresh_store_and_are_repaired_on_connect(self):
        names = ("actions_ref_seq", "events_erased")

        def have(db):
            return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}

        self.assertTrue(set(names) <= have(self.db), "the schema-10 migration creates them")
        for name in names:
            self.db.execute(f"DROP INDEX {name}")
        self.db.commit()
        path = self.db_path
        self.db.close()
        again = self.E.store_connection.connect(path)
        self.addCleanup(again.close)
        self.assertTrue(set(names) <= have(again), "a store made before them gets them on connect")
        self.assertEqual(again.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)


class Slim(Case):
    """import pass: core.slim behaves like dataclasses for what the hook-path modules use, and the
    hook path no longer loads dataclasses."""

    def classes(self, module):
        src = """
@%(m)s.dataclass(frozen=True)
class Frozen:
    a: int
    b: str = "x"
    c: int = %(m)s.field(default=0, compare=False)
    d: dict = %(m)s.field(default_factory=dict, repr=False, compare=False)

@%(m)s.dataclass
class Plain:
    xs: list = %(m)s.field(default_factory=list)
    n: int = 1
"""
        names = {"slim": self.slim, "dataclasses": __import__("dataclasses")}
        scope = {"slim": names["slim"], "dataclasses": names["dataclasses"]}
        exec(src % {"m": module}, scope)
        return scope["Frozen"], scope["Plain"]

    @property
    def slim(self):
        from tabstop.core import slim

        return slim

    @new
    def test_slim_matches_dataclasses_on_what_the_hook_modules_use(self):
        import dataclasses

        results = []
        for module, replace in (("dataclasses", dataclasses.replace), ("slim", self.slim.replace)):
            Frozen, Plain = self.classes(module)
            f, g = Frozen(1), Frozen(1, "x", 5, {"k": 1})
            r = [
                repr(f),
                repr(g),
                f == g,
                f != Frozen(2),
                hash(f) == hash(g),
                f == (1, "x", 0),
                repr(replace(g, a=9)),
                replace(g, a=9).d,
                Frozen(1).d is not Frozen(1).d,
            ]
            with self.assertRaises(AttributeError):
                f.a = 3
            with self.assertRaises(AttributeError):
                del f.a
            p, q = Plain(), Plain([1], 2)
            r += [
                repr(p),
                repr(q),
                p == Plain(),
                p != q,
                Plain().xs is not Plain().xs,
                replace(q, n=7).xs == [1],
            ]
            with self.assertRaises(TypeError):
                hash(p)
            q.n = 3
            r.append(q.n)
            self.assertEqual(list(Frozen.__dataclass_fields__), ["a", "b", "c", "d"])
            results.append(
                [
                    x.replace("dataclasses", "").replace("slim", "") if isinstance(x, str) else x
                    for x in r
                ]
            )
        self.assertEqual(results[0], results[1])

    @new
    def test_slim_refuses_what_it_does_not_support(self):
        slim = self.slim

        for options in (
            {"kw_only": True},
            {"slots": True},
            {"order": True},
            {"eq": False},
            {"repr": False},
            {"init": False},
            {"unsafe_hash": True},
        ):
            with self.subTest(options), self.assertRaises(TypeError):
                scope = {"slim": slim}
                exec(
                    "@slim.dataclass(**options)\nclass C:\n    a: int = 0\n",
                    scope,
                    {"options": options, "slim": slim},
                )
        for option in ({"init": False}, {"kw_only": True}, {"hash": False}, {"metadata": {}}):
            with self.subTest(field=option), self.assertRaises(TypeError):
                slim.field(**option)
        for body in (
            "    a: int = 0\n    def __post_init__(self): pass\n",
            "    a: ClassVar[int] = 0\n",
            "    a: 'dataclasses.InitVar[int]'\n",
            "    a: int = 0\n    b: int\n",
        ):
            with self.subTest(body=body), self.assertRaises(TypeError):
                exec(
                    "@slim.dataclass\nclass C:\n" + body,
                    {
                        "slim": slim,
                        "ClassVar": __import__("typing").ClassVar,
                        "dataclasses": __import__("dataclasses"),
                    },
                )

    @new
    def test_prompt_hook_does_not_load_dataclasses_or_inspect(self):
        code = (
            "import sys, io; sys.path.insert(0, {!r}); "
            "import tabstop.hooks.session, tabstop.hooks.prompt, tabstop.hooks.catchup; "
            "print(sorted(m "
            "for m in ('dataclasses', 'inspect', 'ast') if m in sys.modules))".format(
                str(ROOT / "src")
            )
        )
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
        )
        self.assertEqual(done.stdout.strip(), "[]", done.stderr[-300:])


class ScenarioRegressions(Case):
    """each reported defect gets the scenario that reproduced it."""

    def two_projects(self):
        repos = {}
        for name in ("ra", "rb"):
            path = self.dir / name
            (path / ".git").mkdir(parents=True, exist_ok=True)
            repos[name] = str(path.resolve())
        out = self.dir / "out"
        (out / ".git").mkdir(parents=True, exist_ok=True)
        for name, sid, at in (
            ("ra", "sa", readlib.START),
            ("rb", "sb", readlib.START + __import__("datetime").timedelta(hours=5)),
        ):
            self.talk(sid, repos[name], f"tabstop open: note of {name}", at=at)
        self.read()
        self.E.store_scope.remove_scope(self.db, None)
        for repo in repos.values():
            self.E.store_scope.add_scope(self.db, repo)
        self.db.commit()
        return repos, str(out.resolve())

    @new
    def test_project_order_ignores_excluded_events(
        self,
    ):  # active_projects aggregated MAX(at) over events of folders out of scope
        repos, out = self.two_projects()
        before = self.E.view.active_projects(self.db, None, True)
        self.assertEqual(len(before), 2, before)
        self.raw_event(
            "sx",
            "ex",
            out,
            "excluded but newest",
            root=repos["ra"],
            at="2026-11-03T10:00:00+00:00",
            how="typed",
            who="you",
        )
        self.db.commit()
        self.assertEqual(
            self.E.view.active_projects(self.db, None, True),
            before,
            "one excluded event changed which project is newest",
        )

    @new
    def test_project_order_uses_the_snapshot_verdict_not_a_fresh_filesystem_look(self):
        repos, _out = self.two_projects()
        nested = Path(repos["ra"]) / "nested"
        (nested / ".git").mkdir(parents=True)
        self.raw_event(
            "sn",
            "en",
            str(nested),
            "newest in a nested repository",
            root=repos["ra"],
            at="2026-11-03T10:00:00+00:00",
            how="typed",
            who="you",
        )
        self.db.commit()
        self.E.projects.git_root.cache_clear()
        seen = self.E.view.view(
            self.db, __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        )  # the snapshot: the nested repository is excluded
        before = self.E.view.active_projects(self.db, seen, True)
        self.assertEqual(len(before), 2)
        shutil.rmtree(nested / ".git")
        self.E.projects.git_root.cache_clear()
        self.assertEqual(
            self.E.view.active_projects(self.db, seen, True),
            before,
            "the filesystem changed after the snapshot; the verdict did not",
        )

    @new
    def test_an_empty_folder_event_is_not_admitted_by_another_projects_init_event(self):
        repos, _out = self.two_projects()
        self.raw_event(
            "si",
            "init-b1",
            "",
            "imported",
            root=repos["rb"],
            at="2026-11-02T11:00:00+00:00",
            how="typed",
            who="you",
        )
        self.db.commit()
        before = self.E.view.active_projects(self.db, None, True)
        self.raw_event(
            "sz",
            "plain-empty",
            "",
            "no recorded folder",
            root=repos["ra"],
            at="2026-11-03T10:00:00+00:00",
            how="typed",
            who="you",
        )
        self.db.commit()
        self.assertEqual(
            self.E.view.active_projects(self.db, None, True),
            before,
            "an event with no recorded folder and no init note authorizes nothing",
        )

    @new
    def test_production_callers_of_active_projects_have_the_snapshot_loaded(self):
        import ast

        sources = sorted((ROOT / "src" / "tabstop").rglob("*.py"))
        for path in sources:
            for node in ast.walk(ast.parse(path.read_text())):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "attr", getattr(node.func, "id", ""))
                    == "active_projects"
                ):
                    self.assertTrue(
                        len(node.args) >= 2 or node.keywords,
                        f"{path.name}:{node.lineno} passes the view that loaded the snapshot",
                    )

    def shop_pair(self):
        """Two projects named shop in different parents, both in scope, each with a pending note."""
        repos = []
        for parent in ("d1", "d2"):
            path = self.dir / parent / "shop"
            (path / ".git").mkdir(parents=True, exist_ok=True)
            repos.append(str(path.resolve()))
        self.talk("s1", repos[0], "tabstop open: first shop note")
        self.talk("s2", repos[1], "tabstop open: second shop note")
        self.read()
        self.E.store_scope.remove_scope(self.db, None)
        for repo in repos:
            self.E.store_scope.add_scope(self.db, repo)
        self.db.commit()
        return repos

    @new
    def test_ordering_and_membership_use_the_snapshot_when_either_table_is_loaded(
        self,
    ):  # the fallback ran when one of the two tables was missing
        repos, _out = self.two_projects()
        nested = Path(repos["ra"]) / "nested"
        (nested / ".git").mkdir(parents=True)
        self.raw_event(
            "sn",
            "en",
            str(nested),
            "newest in a nested repository",
            root=repos["ra"],
            at="2026-11-03T10:00:00+00:00",
            how="typed",
            who="you",
        )
        self.db.commit()
        self.E.projects.git_root.cache_clear()
        seen = self.E.view.view(
            self.db, __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        )
        before = self.E.view.active_projects(self.db, seen, True)
        members = self.E.view.not_shut_out(self.db, seen)
        self.db.execute("DROP TABLE temp.allowed_init")  # only allowed_folders is left
        shutil.rmtree(nested / ".git")
        self.E.projects.git_root.cache_clear()
        self.assertEqual(
            self.E.view.active_projects(self.db, seen, True),
            before,
            "ordering still follows the snapshot",
        )
        self.assertEqual(self.E.view.not_shut_out(self.db, seen), members, "and so does membership")

    @new
    def test_show_refuses_a_message_in_an_ignored_subfolder_of_an_admitted_root(self):
        import io
        from contextlib import redirect_stdout

        repo = self.dir / "rs"
        (repo / ".git").mkdir(parents=True)
        sub = repo / "sub"
        sub.mkdir()
        repo, sub = str(repo.resolve()), str(sub.resolve())
        self.raw_event("sr", "e-root", repo, "ROOTWORDS here", root=repo, how="typed", who="you")
        self.E.store_scope.remove_scope(self.db, None)
        self.E.store_scope.add_scope(self.db, repo)
        self.E.store_scope.ignore(self.db, sub)
        self.raw_event(
            "ss", "e-sub", sub, "SUBWORDS secret", root=repo, how="typed", who="you"
        )  # arrives after the ignore, so nothing hid it
        self.db.commit()
        for as_json in (False, True):
            with self.subTest(json=as_json):
                out = io.StringIO()
                with redirect_stdout(out), self.assertRaises(self.E.store_errors.UnknownRef):
                    show.show(self.db, "e-sub", as_json)
                self.assertNotIn("SUBWORDS", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            show.show(self.db, "e-root")
        self.assertIn("ROOTWORDS", out.getvalue(), "the admitted folder's message still shows")

    def init_setup(self):
        repo = self.dir / "ri"
        (repo / ".git").mkdir(parents=True)
        sub = repo / "sub"
        sub.mkdir()
        repo, sub = str(repo.resolve()), str(sub.resolve())
        self.raw_event(
            "si1", "e-in", repo, "ADMITTEDWORDS about the work", root=repo, how="typed", who="you"
        )
        self.E.store_scope.remove_scope(self.db, None)
        self.E.store_scope.add_scope(self.db, repo)
        self.E.store_scope.ignore(self.db, sub)
        self.raw_event(
            "si2", "e-out", sub, "EXCLUDEDWORDS secret", root=repo, how="typed", who="you"
        )  # arrives after the ignore
        self.db.commit()
        return repo, sub

    @new
    def test_first_run_count_is_printed_only_after_acceptance(
        self,
    ):  # the count line was printed outside any snapshot
        import io
        from contextlib import redirect_stderr

        from tabstop.core import readctx

        a, b = self.dir / "fa", self.dir / "fb"
        for path in (a, b):
            (path / ".git").mkdir(parents=True)
        a, b = str(a.resolve()), str(b.resolve())
        self.talk("fa1", a, "tabstop open: one")
        self.talk("fb1", b, "tabstop open: two")
        self.read()
        self.E.store_scope.remove_scope(self.db, None)
        self.E.store_scope.add_scope(self.db, a)
        self.E.store_scope.add_scope(self.db, b)
        self.db.commit()
        fired = []

        def revoke(stage):
            if stage == "rendered" and not fired:
                fired.append(1)
                self.E.store_scope.ignore(self.db, b)
                self.db.commit()

        err = io.StringIO()
        readctx.on_render = revoke
        try:
            with redirect_stderr(err):
                status.first_run_line(self.db)
        finally:
            readctx.on_render = None
        self.assertTrue(fired, "the count was read inside a snapshot")
        self.assertEqual(
            err.getvalue().strip(),
            "Read 1 transcript.",
            "counted after the revocation, from the accepted snapshot",
        )

    @new
    def test_message_counts_reach_a_surface_only_from_authorized_rows(
        self,
    ):  # audit: typed_since, from_codex and codex_lines counted every row of the project
        from tabstop.core import readctx

        repo, sub = self.init_setup()
        self.raw_event(
            "codex:in", "c-in", repo, "codex admitted", root=repo, how="typed", who="you"
        )
        self.raw_event(
            "codex:out", "c-out", sub, "codex excluded", root=repo, how="typed", who="you"
        )  # after the ignore: nothing hid it
        self.db.commit()
        project = self.project(repo)
        ctx = readctx.ReadContext(self.db)
        try:
            self.assertEqual(
                since.typed_since(self.db, project, ""),
                2,
                "two admitted messages (one local, one codex); the two excluded ones are not "
                "counted",
            )
            self.assertEqual(since.from_codex(self.db, project, ""), " (1 from Codex)")
            self.assertIn(
                "1 message from Codex sessions",
                render_status.codex_line(self.db, project),
            )
        finally:
            ctx.close()

    def revoked_note_setup(self):
        repo = self.dir / "rn"
        (repo / ".git").mkdir(parents=True, exist_ok=True)
        sub = repo / "sub"
        sub.mkdir(exist_ok=True)
        repo, sub = str(repo.resolve()), str(sub.resolve())
        self.talk("sn", sub, "tabstop open: SECRETWORDS pending thing")
        self.read()
        self.E.store_scope.remove_scope(self.db, None)
        self.E.store_scope.add_scope(self.db, repo)
        self.db.commit()
        return repo, sub

    def printed_with_a_revocation_after_the_read(self, sub, run):
        import io
        from contextlib import redirect_stdout

        from tabstop.core import readctx

        fired = []

        def revoke(stage):
            if stage == "rendered" and not fired:
                fired.append(1)
                self.E.store_scope.ignore(self.db, sub)  # a user command lands after the first read
                self.db.commit()

        out = io.StringIO()
        readctx.on_render = revoke
        try:
            with redirect_stdout(out):
                run()
        finally:
            readctx.on_render = None
        return out.getvalue(), fired

    def shown_refused(self, ref):
        with self.assertRaises(
            self.E.store_errors.UnknownRef
        ):  # after the revocation the id is unknown, as it is to anyone outside the scope
            show.show(self.db, ref)

    @new
    def test_show_reads_inside_a_snapshot_and_honours_a_revocation(self):

        _repo, sub = self.revoked_note_setup()
        ref = self.sql("SELECT ref FROM event_rows WHERE session = 'sn' AND who = 'ai' LIMIT 1")[0][
            0
        ]
        text, fired = self.printed_with_a_revocation_after_the_read(
            sub, lambda: self.shown_refused(ref)
        )
        self.assertTrue(fired, "show went through read_surface")
        self.assertNotIn("SECRETWORDS", text)

    @new
    def test_overview_reads_inside_a_snapshot_and_honours_a_revocation(self):

        repo, sub = self.revoked_note_setup()
        for as_json in (False, True):
            with self.subTest(json=as_json):
                self.E.store_scope.remove_scope(self.db, None)
                self.E.store_scope.add_scope(self.db, repo)
                self.sql("DELETE FROM ignored")
                self.db.commit()
                text, fired = self.printed_with_a_revocation_after_the_read(
                    sub, lambda as_json=as_json: status.overview_command(self.db, as_json, False)
                )
                self.assertTrue(fired, "overview went through read_surface")
                self.assertNotIn("SECRETWORDS", text)

    @new
    def test_session_start_in_a_closed_folder_says_nothing_and_acknowledges_nothing(
        self,
    ):  # deliver ran although nothing was emitted
        import json
        from unittest import mock

        repo, _sub = self.revoked_note_setup()
        self.E.store_scope.ignore(self.db, repo)
        self.db.commit()
        said, delivered = [], []
        real = self.E.store_meta.deliver

        def spy_deliver(*args, **kwargs):
            delivered.append(args[1:3])
            return real(*args, **kwargs)

        data = json.dumps(
            {
                "cwd": repo,
                "session_id": "hookclosed",
                "transcript_path": str(self.dir / "none.jsonl"),
            }
        )
        with (
            mock.patch.object(guard.Watchdog, "say", lambda _dog, text: said.append(text)),
            mock.patch.object(self.E.store_meta, "deliver", spy_deliver),
            mock.patch.object(
                __import__("tabstop.ingest.reader", fromlist=["start"]),
                "start",
                lambda _program: False,
            ),
            mock.patch.dict(
                __import__("os").environ,
                {
                    "TABSTOP_DB": str(self.db_path),
                    "TABSTOP_TRANSCRIPTS": str(self.root),
                    "TABSTOP_READER": "off",
                },
            ),
        ):
            hooks_session.hook(data)
        self.assertEqual(said, [], "nothing is said for a closed folder")
        self.assertEqual(
            delivered, [], "and nothing is acknowledged: the session cursor does not move"
        )

    OLD_INITIAL_CURSOR = """
        best = db.execute(f"SELECT COALESCE(MAX(n.seq), 0) FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref WHERE n.at <= ? AND {AUTHORIZED_NOTE}", (began,)).fetchone()[0]
        acted = {row["ref"]: row["seq"] for row in db.execute("SELECT ref, MAX(seq) AS seq FROM actions WHERE at <= ? GROUP BY ref", (began,))}
        refs = sorted(acted)
        for start in range(0, len(refs), 400):
            chunk = refs[start:start + 400]
            marks = ",".join("?" * len(chunk))
            ok = {row[0] for row in db.execute(f"SELECT DISTINCT n.ref FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref WHERE n.ref IN ({marks}) AND {AUTHORIZED_NOTE}", chunk)}
            ok |= {row[0] for row in db.execute(f"SELECT DISTINCT e.ref FROM event_rows e WHERE e.ref IN ({marks}) AND {AUTHORIZED_MESSAGE}", chunk)}
            best = max([best] + [acted[ref] for ref in ok])
        return best
    """  # noqa: E501

    def reference_cursor(self, began):
        from tabstop.store.refs import AUTHORIZED_MESSAGE, AUTHORIZED_NOTE

        local = {}
        exec(
            "def f(db, began):" + self.OLD_INITIAL_CURSOR,
            {"AUTHORIZED_NOTE": AUTHORIZED_NOTE, "AUTHORIZED_MESSAGE": AUTHORIZED_MESSAGE},
            local,
        )
        return local["f"](self.db, began)

    @new
    def test_first_prompt_cursor_is_flat_in_unauthorized_actions(
        self,
    ):  # the walk down the newest actions read every unauthorized one first
        import datetime

        from tabstop.core import readctx

        _repo, _sub = self.revoked_note_setup()
        outside = self.dir / "elsewhere"
        (outside / ".git").mkdir(parents=True)
        self.E.store_scope.add_scope(self.db, str(outside.resolve()))
        self.talk("so", str(outside.resolve()), "tabstop open: outside the scope")
        self.read()
        self.E.store_scope.remove_scope(self.db, str(outside.resolve()))
        self.db.commit()
        ref = self.sql("SELECT n.ref FROM note_rows n WHERE n.session = 'so' LIMIT 1")[0][0]
        began = (readlib.START + datetime.timedelta(days=30)).isoformat()
        measured = {}
        for count in (100, 10000):
            self.db.execute("DELETE FROM actions")
            self.db.execute("BEGIN")
            for _i in range(count):
                self.db.execute(
                    "INSERT INTO actions (ref, at, action, seq) VALUES (?, ?, 'forget', ?)",
                    (ref, "2026-11-01T10:00:00+00:00", self.E.store_meta.next_seq(self.db)),
                )
            self.db.execute("COMMIT")
            ctx = readctx.ReadContext(self.db, session="fresh")
            try:
                steps = [0]
                self.db.set_progress_handler(
                    lambda steps=steps: steps.__setitem__(0, steps[0] + 1) or 0, 1
                )
                got = delta.initial_cursor(self.db, began)
                self.db.set_progress_handler(None, 0)
                self.assertEqual(
                    got,
                    self.reference_cursor(began),
                    f"{count} unauthorized actions: the cursor is what the full aggregation gave",
                )
            finally:
                ctx.close()
            measured[count] = steps[0]
        self.assertLessEqual(
            measured[10000],
            measured[100] * 1.3 + 300,
            f"SQLite steps grew with unauthorized actions: {measured}",
        )

    def steps_for(self, began, setup, counts=(100, 10000)):
        from tabstop.core import readctx

        measured = {}
        for count in counts:
            self.db.execute("DELETE FROM actions")
            self.db.execute("BEGIN")
            setup(count)
            self.db.execute("COMMIT")
            ctx = readctx.ReadContext(self.db, session="fresh")
            try:
                steps = [0]
                self.db.set_progress_handler(
                    lambda steps=steps: steps.__setitem__(0, steps[0] + 1) or 0, 1
                )
                got = delta.initial_cursor(self.db, began)
                self.db.set_progress_handler(None, 0)
                self.assertEqual(
                    got,
                    self.reference_cursor(began),
                    f"{count}: the cursor is what the full aggregation gave",
                )
            finally:
                ctx.close()
            measured[count] = steps[0]
        return measured

    @new
    def test_first_prompt_cursor_is_flat_in_unauthorized_erases(self):
        import datetime

        _repo, _sub = self.revoked_note_setup()
        outside = self.dir / "elsewhere2"
        (outside / ".git").mkdir(parents=True)
        self.E.store_scope.add_scope(self.db, str(outside.resolve()))
        self.talk("so2", str(outside.resolve()), "tabstop open: outside")
        self.read()
        self.E.store_scope.remove_scope(self.db, str(outside.resolve()))
        self.db.commit()
        event = self.sql("SELECT ref FROM event_rows WHERE session = 'so2' LIMIT 1")[0][0]
        self.db.execute(
            "UPDATE event_rows SET text = '' WHERE ref = ?", (event,)
        )  # what an erase does to its message
        began = (readlib.START + datetime.timedelta(days=30)).isoformat()
        measured = self.steps_for(
            began,
            lambda count: [
                self.db.execute(
                    "INSERT INTO actions (ref, at, action, seq) VALUES (?, ?, 'erase', ?)",
                    (event, "2026-11-01T10:00:00+00:00", self.E.store_meta.next_seq(self.db)),
                )
                for _ in range(count)
            ],
        )
        self.assertLessEqual(
            measured[10000],
            measured[100] * 1.3 + 300,
            f"SQLite steps grew with unauthorized erases: {measured}",
        )

    @new
    def test_first_prompt_cursor_is_flat_in_actions_on_one_authorized_note(self):
        import datetime

        _repo, _sub = self.revoked_note_setup()
        ref = self.sql("SELECT ref FROM note_rows LIMIT 1")[0][0]
        began = (readlib.START + datetime.timedelta(days=30)).isoformat()
        measured = self.steps_for(
            began,
            lambda count: [
                self.db.execute(
                    "INSERT INTO actions (ref, at, action, seq) VALUES (?, ?, 'forget', ?)",
                    (ref, "2026-11-01T10:00:00+00:00", self.E.store_meta.next_seq(self.db)),
                )
                for _ in range(count)
            ],
        )
        self.assertLessEqual(
            measured[10000],
            measured[100] * 1.3 + 300,
            f"SQLite steps grew with the actions of one note: {measured}",
        )

    @new
    def test_first_prompt_cursor_equals_the_old_aggregation_on_random_action_histories(self):
        import datetime
        import random

        from tabstop.core import readctx

        folders = []
        for i in range(6):
            path = self.dir / f"rf{i}"
            (path / ".git").mkdir(parents=True)
            folders.append(str(path.resolve()))
            self.talk(
                f"r{i}",
                folders[-1],
                f"tabstop open: random note {i}",
                f"tabstop decided: second {i}",
            )
        self.read()
        self.E.store_scope.remove_scope(self.db, None)
        for folder in folders[:3]:
            self.E.store_scope.add_scope(self.db, folder)
        self.db.commit()
        notes = [r[0] for r in self.sql("SELECT ref FROM note_rows")]
        all_events = [r[0] for r in self.sql("SELECT ref FROM event_rows")]
        events = all_events[
            ::2
            # erase scrubs a message's text, and a message ref carries only an erase: these are the
            # erased ones
        ]
        for ref in events:
            self.db.execute("UPDATE event_rows SET text = '' WHERE ref = ?", (ref,))
        began = (readlib.START + datetime.timedelta(days=1)).isoformat()
        early, late = (
            "2026-11-01T10:00:00+00:00",
            (readlib.START + datetime.timedelta(days=9)).isoformat(),
        )
        ctx = readctx.ReadContext(self.db, session="fresh")
        self.addCleanup(ctx.close)
        top = self.sql("SELECT value FROM meta WHERE key = 'seq'")[0][0]
        seen_cursors = set()
        for seed in range(300):
            rng = random.Random(seed)
            self.db.execute("DELETE FROM actions")
            for _ in range(rng.randint(0, 9)):
                kind = rng.choice(("note", "note", "event", "missing"))
                ref = (
                    rng.choice(notes)
                    if kind == "note"
                    else rng.choice(events)
                    if kind == "event"
                    else f"missing-{rng.randint(0, 3)}"
                )
                action = (
                    "erase"
                    if kind == "event"
                    else rng.choice(("forget", "unforget", "done", "reopen", "erase"))
                )
                self.db.execute(
                    "INSERT INTO actions (ref, at, action, seq) VALUES (?, ?, ?, ?)",
                    (ref, rng.choice((early, late)), action, rng.randint(1, top + 6)),
                )  # seqs tie on purpose
            expected = self.reference_cursor(began)
            self.assertEqual(delta.initial_cursor(self.db, began), expected, f"seed {seed}")
            seen_cursors.add(expected)
        self.assertGreater(
            len(seen_cursors), 3, "the histories reach different cursors, so the comparison bites"
        )

    @new
    def test_prompt_build_asks_for_the_session_cursor_once(self):
        from unittest import mock

        from tabstop.core import readctx

        _repo, _sub = self.revoked_note_setup()
        calls = []
        real = delta.initial_cursor
        with mock.patch.object(
            delta, "initial_cursor", lambda *a, **k: (calls.append(1), real(*a, **k))[1]
        ):
            ctx = readctx.ReadContext(self.db, session="fresh2")
            try:
                first = readdelta.delta_cursor(ctx, "2026-11-20T00:00:00+00:00")
                second = readdelta.delta_cursor(ctx, "2026-11-20T00:00:00+00:00")
            finally:
                ctx.close()
        self.assertEqual((first, len(calls)), (second, 1), "one computation per snapshot")


if __name__ == "__main__":
    unittest.main()
